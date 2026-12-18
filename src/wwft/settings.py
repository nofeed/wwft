"""Every setting wwft keeps, one logged write path for all of them, and the setup gate."""

import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    with_config,
)

from wwft import config, embeddings, jobs, skills
from wwft.db import get_meta, inserted_id, now, open_db, set_meta
from wwft.eligibility import country_code, region_id, work_right
from wwft.extract import cefr_level
from wwft.extraction.models import ContractType
from wwft.extraction.vocabulary import vocabulary
from wwft.layers import ACTIVE, GLOBAL, LayerError, check_layer, field_key, split_key
from wwft.messages import t
from wwft.packs import (
    CefrLevel,
    Company,
    Currency,
    MarketPack,
    NonEmpty,
    PackError,
    Seniority,
    WorkModePhrases,
    all_families,
    boards,
    installed_packs,
    load_packs,
    union_words,
)
from wwft.paths import Paths, resolve_paths
from wwft.pay import ECB_SNAPSHOT, RATES
from wwft.sources import discover_sources

Source = Literal["resume", "user", "migration", "prefill", "undo", "learned"]
UNKNOWN = "unknown"
REDACTED = "<redacted>"
SET, NOT_SET = "set", "not set"
NO_DEFAULT: Any = object()
SETUP_DONE_KEY = "setup_completed_at"
UNSEEN_SOURCES = ("migration", "prefill")

Remote = Literal["onsite", "hybrid", "remote", "any"]
# The verification categories a job is shown in, strongest first (04, Verification categories).
ShownVerification = Literal["verified_ats", "verified_page", "likely_open", "unverifiable"]
Cefr = Literal[CefrLevel, "native"]
ProtectedCategory = Literal["yes", "no", "prefer_not_to_say"]
Percent = Annotated[int, Field(ge=0, le=100)]
CompanyRef = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]+:[A-Za-z0-9._-]+$")]
# A source, one country of it (adzuna:it), or that country's remote call (adzuna:it:remote).
SourceRef = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z][a-z0-9_]*(:[a-z]+){0,2}$")
]
WorkRight = Annotated[str, AfterValidator(work_right)]
RegionId = Annotated[str, AfterValidator(region_id)]
CountryCode = Annotated[str, AfterValidator(country_code)]
LanguageCode = Annotated[str, StringConstraints(pattern=r"^[a-z]{2}$")]


class SettingError(Exception):
    pass


@dataclass(frozen=True)
class Store:
    conn: sqlite3.Connection
    paths: Paths


@contextmanager
def open_store() -> Iterator[Store]:
    paths = resolve_paths()
    conn = open_db(paths)
    try:
        yield Store(conn, paths)
    finally:
        conn.close()


class SpokenLanguage(BaseModel):
    language: LanguageCode
    level: Cefr


class SalaryFloor(BaseModel):
    amount: int = Field(gt=0)
    currency: Currency


@with_config(ConfigDict(extra="forbid"))
class ScoreWeights(TypedDict):
    skill: Percent
    seniority: Percent
    location: Percent
    language: Percent
    salary: Percent


WEIGHTS_HOW = "write weights in percent, e.g. skill=50, seniority=20, location=15, language=10, salary=5"


def _items(text: str) -> list[str]:
    return [item.strip() for item in text.split(",") if item.strip()]


def _language_code(name: str) -> str:
    name = name.strip().lower()
    code = name if re.fullmatch(r"[a-z]{2}", name) else vocabulary().code_by_name.get(name)
    if code is None:
        raise SettingError(f"unknown language {name!r}: use a two-letter code such as it or en")
    return code


def _language_codes(text: str) -> list[str]:
    return [_language_code(item) for item in _items(text)]


def _languages(text: str) -> list[dict[str, str]]:
    pairs = [re.split(r"[:\s]+", item, maxsplit=1) for item in _items(text)]
    if any(len(pair) != 2 for pair in pairs):
        raise SettingError("write spoken languages as language and level, e.g. it native, english C1")
    return [{"language": _language_code(lang), "level": cefr_level(level)} for lang, level in pairs]


def _salary(text: str) -> dict[str, Any]:
    parts = text.split()
    if len(parts) != 2 or not parts[0].isdigit():
        raise SettingError("write the salary floor as amount and currency, e.g. 60000 EUR")
    return {"amount": int(parts[0]), "currency": parts[1].upper()}


def _pairs(how: str) -> Callable[[str], dict[str, float]]:
    """Parses "name=number, other=number", commas or spaces between pairs, each name once; `how` says how
    to write it."""

    def parse(text: str) -> dict[str, float]:
        items = re.split(r"[,\s]+", re.sub(r"\s*=\s*", "=", text.strip()))
        try:
            pairs = [(name, float(value)) for name, value in (item.split("=", 1) for item in items if item)]
        except ValueError as exc:
            raise SettingError(how) from exc
        found = dict(pairs)
        if len(found) < len(pairs):
            raise SettingError(f"{how}; give each name once")
        return found

    return parse


RATES_HOW = "write the date and the units per euro, e.g. 2026-12-16 CHF=0.93, USD=1.07"


def _rates(text: str) -> dict[str, Any]:
    as_of, *rest = text.split(maxsplit=1) or [""]
    return {"as_of": as_of, "per_eur": _pairs(RATES_HOW)(" ".join(rest).upper())}


def _number(name: str, kind: type[float] | type[int]) -> Callable[[str], float]:
    def parse(text: str) -> float:
        try:
            return kind(text)
        except ValueError as exc:
            raise SettingError(f"write {name} as a number, e.g. {kind(5)}") from exc

    return parse


def groups(how: str) -> Callable[[str], dict[str, list[str]]]:
    """Parses "key: a, b; other: c" into lists per key (a repeated key adds to its list); `how` says how to
    write it."""

    def parse(text: str) -> dict[str, list[str]]:
        parts = [part.split(":", 1) for part in text.split(";") if part.strip()]
        if any(len(part) != 2 for part in parts):
            raise SettingError(how)
        found: dict[str, list[str]] = {}
        for key, words in parts:
            found.setdefault(key.strip(), []).extend(_items(words))
        return found

    return parse


@dataclass(frozen=True)
class Setting:
    name: str
    help: str
    type: TypeAdapter[Any]
    parse_text: Callable[[str], Any]
    secret: bool = False
    sensitive: bool = False  # stored and logged locally, but every output shows only set or not set
    # Runs in the same transaction after the value is stored; returns the effect to report.
    after: Callable[[sqlite3.Connection], dict[str, Any]] | None = None
    default: Any = NO_DEFAULT  # a setting with none is unknown until set: it comes from you, never assumed

    def shown(self, value: Any) -> Any:
        """The value as outputs show it: a secret redacted, a sensitive one only as set or not set."""
        if self.secret:
            return REDACTED if value else None
        if self.sensitive:
            return NOT_SET if value is None else SET
        return value

    @property
    def source_and_field(self) -> tuple[str, str]:
        _, source, field = self.name.split(".")
        return source, field


def retag_jobs(conn: sqlite3.Connection) -> dict[str, Any]:
    changed = jobs.retag(conn, work_mode_phrases(conn, active_packs(conn)))
    return {"retagged": changed} if changed else {}


DECLARED: tuple[Setting, ...] = (
    Setting(
        "markets",
        "country packs, comma separated, e.g. it",
        TypeAdapter(list[NonEmpty]),
        _items,
        after=retag_jobs,
    ),  # fmt: skip
    Setting("role_families", "role family ids, comma separated", TypeAdapter(list[NonEmpty]), _items),
    Setting(
        "skills",
        "languages, frameworks and tools you know, comma separated",
        TypeAdapter(list[NonEmpty]),
        _items,
    ),
    Setting(
        "preferred_stack",
        "languages or frameworks you prefer, best first, comma separated; they raise the score in that order",
        TypeAdapter(list[NonEmpty]),
        _items,
        default=None,
    ),
    Setting("locations", "cities or regions, comma separated", TypeAdapter(list[NonEmpty]), _items),
    Setting("remote", "onsite, hybrid, remote or any", TypeAdapter(Remote), str.strip),
    Setting(
        "remote.respect_region_restrictions",
        "set aside remote jobs whose stated region excludes your work rights: on or off",
        TypeAdapter(bool),
        str.strip,
        default=True,
    ),
    Setting(
        "remote.region_coverage",
        "countries a region in an ad covers, replacing wwft's own, e.g. eu: at, be, ch",
        TypeAdapter(dict[RegionId, list[CountryCode]]),
        groups("write countries per region, e.g. eu: at, be, ch; europe: it, gb"),
        default={},
    ),
    Setting(
        "remote.timezone_overlap_check",
        "flag remote jobs whose stated time zone shares fewer than remote.min_overlap_hours of a 9-18 "
        "workday with your own: on or off",
        TypeAdapter(bool),
        str.strip,
        default=True,
    ),
    Setting(
        "remote.min_overlap_hours",
        "working hours a remote job's stated time zone must share with yours, e.g. 4",
        TypeAdapter(Annotated[int, Field(ge=0)]),
        _number("remote.min_overlap_hours", int),
        default=4,
    ),
    Setting("salary_floor", "yearly gross, e.g. 60000 EUR", TypeAdapter(SalaryFloor), _salary),
    Setting(
        "spoken_languages",
        "language and CEFR level or native, e.g. it native, english C1",
        TypeAdapter(list[SpokenLanguage]),
        _languages,
    ),
    Setting(
        "work_rights",
        "where you can be hired without a permit: eu, eea or country codes, comma separated",
        TypeAdapter(list[WorkRight]),
        _items,
    ),
    Setting(
        "ranking.embedding_model",
        "ranking model, or off",
        TypeAdapter(NonEmpty),
        str.strip,
        default=embeddings.OFF,
    ),
    Setting(
        "sources.enabled",
        "third-party sources to switch on, comma separated",
        TypeAdapter(list[NonEmpty]),
        _items,
        default=[],
    ),
    Setting(
        "sources.disabled",
        "sources to switch off, or for one country (adzuna:it) or its remote call (adzuna:it:remote)",
        TypeAdapter(list[SourceRef]),
        _items,
        default=[],
    ),
    Setting(
        "sources.rate_limits",
        "HTTP requests per minute per source, e.g. adzuna=30",
        TypeAdapter(dict[NonEmpty, Annotated[float, Field(gt=0)]]),
        _pairs("write rate limits as source=calls per minute, e.g. adzuna=30, lever=10"),
        default={},
    ),
    Setting(
        "sources.max_wait_seconds",
        "longest a search waits for a source's rate limit before skipping it",
        TypeAdapter(Annotated[float, Field(ge=0)]),
        _number("sources.max_wait_seconds", float),
        default=2.0,
    ),
    Setting(
        "sources.adzuna.max_locations_per_search",
        "Adzuna calls per search, one per location; the rest are filtered locally",
        TypeAdapter(Annotated[int, Field(ge=1)]),
        _number("sources.adzuna.max_locations_per_search", int),
        default=5,
    ),
    Setting(
        "search.page_cache_minutes",
        "how long later pages of a search stay available",
        TypeAdapter(Annotated[int, Field(ge=1)]),
        _number("search.page_cache_minutes", int),
        default=30,
    ),
    Setting(
        "work_mode.phrases",
        "wording that marks a job remote or hybrid, replacing the market packs' lists",
        TypeAdapter(WorkModePhrases),
        groups(
            "write phrases per key (remote, hybrid, partial_remote, count_words, day_words, out_of, "
            "share_words), e.g. remote: full remote; partial_remote: smart working; hybrid: ibrido"
        ),
        after=retag_jobs,
        default=None,
    ),
    Setting(
        "sources.companies",
        "extra company boards as ats:slug, comma separated",
        TypeAdapter(list[CompanyRef]),
        _items,
        default=[],
    ),
    Setting(
        "part_time_floor",
        "yearly gross for part-time jobs, e.g. 30000 EUR",
        TypeAdapter(SalaryFloor),
        _salary,
        default=None,
    ),
    Setting(
        "day_rate_floor",
        "the lowest P.IVA day rate you accept, e.g. 300 EUR",
        TypeAdapter(SalaryFloor),
        _salary,
        default=None,
    ),
    Setting(
        "excluded_seniority",
        "stated levels to set aside, comma separated: " + ", ".join(get_args(Seniority)),
        TypeAdapter(list[Seniority]),
        _items,
        default=[],
    ),
    Setting(
        "excluded_contract_type",
        "contract types to set aside when a job offers no other, comma separated: "
        + ", ".join(get_args(ContractType)),
        TypeAdapter(list[ContractType]),
        _items,
        default=[],
    ),
    Setting(
        "excluded_primary_stack",
        "languages or platforms you won't work in as a job's main stack, comma separated",
        TypeAdapter(list[NonEmpty]),
        _items,
        default=[],
    ),
    Setting(
        "excluded_families",
        "role family ids to set aside, comma separated",
        TypeAdapter(list[NonEmpty]),
        _items,
        default=[],
    ),
    Setting(
        "filters.hide_ad_languages",
        "set aside ads written in these languages even when they don't require them, e.g. de",
        TypeAdapter(list[LanguageCode]),
        _language_codes,
        default=[],
    ),
    Setting(
        "driving_licence", "you hold a driving licence: yes or no", TypeAdapter(bool), str.strip, default=None
    ),
    Setting(
        "own_car", "you have a car to get to work: yes or no", TypeAdapter(bool), str.strip, default=None
    ),
    Setting(
        "shifts_ok",
        "shifts, nights or weekends are fine: yes or no",
        TypeAdapter(bool),
        str.strip,
        default=None,
    ),
    Setting("travel_ok", "work travel is fine: yes or no", TypeAdapter(bool), str.strip, default=None),
    Setting(
        "protected_category",
        "registered under L. 68/99 (optional, kept on this computer): yes, no or prefer_not_to_say",
        TypeAdapter(ProtectedCategory),
        str.strip,
        default=None,
        sensitive=True,
    ),
    Setting(
        "salary.floor_tolerance_pct",
        "how far below your floor, in percent, pay may be and still pass; also for the day rate floor",
        TypeAdapter(Annotated[float, Field(ge=0, le=100)]),
        _number("salary.floor_tolerance_pct", float),
        default=0.0,
    ),
    Setting(
        "currency.rates",
        "exchange rates a floor is converted at for pay in another currency: date and units per euro",
        RATES,
        _rates,
        default=ECB_SNAPSHOT,
    ),
    Setting(
        "salary.assume_gross_annual",
        "take annual pay with no gross or net word as gross, the Italian custom: on or off",
        TypeAdapter(bool),
        str.strip,
        default=True,
    ),
    Setting(
        "filters.hide_evergreen",
        "open applications that are not a specific vacancy: on sets them aside, off flags them: on or off",
        TypeAdapter(bool),
        str.strip,
        default=False,
    ),
    Setting(
        "location.max_commute_km",
        "the longest commute you would take, in km",
        TypeAdapter(Annotated[int, Field(ge=1)]),
        _number("location.max_commute_km", int),
        default=None,
    ),
    Setting(
        "applications.reapply_after_days",
        "days after a rejection before the same role is shown again",
        TypeAdapter(Annotated[int, Field(ge=1)]),
        _number("applications.reapply_after_days", int),
        default=180,
    ),
    Setting(
        "applications.generic_title_per_week",
        "times a title may be seen in your searches this week before it is too common for a duplicate note",
        TypeAdapter(Annotated[int, Field(ge=1)]),
        _number("applications.generic_title_per_week", int),
        default=10,
    ),
    Setting(
        "applications.no_response_days",
        "days with no update before wwft proposes no response",
        TypeAdapter(Annotated[int, Field(ge=1)]),
        _number("applications.no_response_days", int),
        default=30,
    ),
    Setting(
        "ranking.weights.remote",
        "score weights in percent when you want remote work",
        TypeAdapter(ScoreWeights),
        _pairs(WEIGHTS_HOW),
        default={"skill": 50, "seniority": 20, "location": 15, "language": 10, "salary": 5},
    ),
    Setting(
        "ranking.weights.onsite",
        "score weights in percent when you want onsite or hybrid work",
        TypeAdapter(ScoreWeights),
        _pairs(WEIGHTS_HOW),
        default={"skill": 35, "seniority": 15, "location": 30, "language": 10, "salary": 10},
    ),
    Setting(
        "verify.top_n",
        "how many of the best results each search verifies",
        TypeAdapter(Annotated[int, Field(ge=0)]),
        _number("verify.top_n", int),
        default=20,
    ),
    Setting(
        "min_verification",
        "the weakest verification of a checked job: verified_ats, verified_page, likely_open, unverifiable",
        TypeAdapter(ShownVerification),
        str.strip,
        default="unverifiable",
    ),
    Setting(
        "verify.max_age_days",
        "days after its first date a job no employer page confirms is probably closed",
        TypeAdapter(Annotated[int, Field(ge=1)]),
        _number("verify.max_age_days", int),
        default=60,
    ),
    Setting("sources.adzuna.app_id", "Adzuna app id", TypeAdapter(NonEmpty), str.strip, secret=True),
    Setting("sources.adzuna.app_key", "Adzuna app key", TypeAdapter(NonEmpty), str.strip, secret=True),
    Setting("sources.jooble.key", "Jooble Italy API key", TypeAdapter(NonEmpty), str.strip, secret=True),
)
SETTINGS: dict[str, Setting] = {s.name: s for s in DECLARED}
# The flat names from before setting names were dotted; they keep working until C1.
ALIASES = {
    "embedding_model": "ranking.embedding_model",
    "enabled_sources": "sources.enabled",
    "disabled_sources": "sources.disabled",
    "rate_limits": "sources.rate_limits",
    "work_mode_phrases": "work_mode.phrases",
    "companies": "sources.companies",
}
PREFERENCES = [s for s in SETTINGS.values() if not s.secret]
# The profile (02): what save_profile and get_profile carry; the rest are search and app settings.
PROFILE_FIELDS = (
    "role_families", "skills", "preferred_stack", "locations", "remote", "work_rights", "salary_floor",
    "part_time_floor", "day_rate_floor", "excluded_primary_stack", "excluded_families", "spoken_languages",
    "protected_category", "driving_licence", "own_car", "shifts_ok", "travel_ok",
)  # fmt: skip


def terminal_only(name: str) -> str:
    return t(
        "setting.terminal_only", "{name} is private: set it in a terminal with `wwft set {name}`", name=name
    )


def refuse_sensitive(name: str) -> None:
    """The AI never carries a sensitive value; `name` may carry a layer."""
    spec = setting(split_key(name)[1])
    if spec.sensitive:
        raise SettingError(terminal_only(spec.name))


def setting(name: str) -> Setting:
    name = ALIASES.get(name, name)
    if name not in SETTINGS:
        raise SettingError(f"unknown setting {name!r}; known: {', '.join(SETTINGS)}")
    return SETTINGS[name]


def _check_model(name: str) -> None:
    try:
        known = embeddings.supported_models()
    except ImportError as exc:
        raise SettingError(
            "ranking models need the embeddings extra: pip install 'wwft[embeddings]'"
        ) from exc
    if name not in known:
        raise SettingError(
            f"unknown model {name!r}; use off, {embeddings.DEFAULT_MODEL} or {embeddings.E5_SMALL}"
        )


def _skill_ids(values: list[str]) -> list[str]:
    return list(dict.fromkeys(skills.canonical(value) for value in values))


def _known_skills(
    wanted: Callable[[skills.Skill], bool], refuse: Callable[[str], str]
) -> Callable[[list[str]], list[str]]:
    """Skill ids the taxonomy knows and `wanted` accepts; `refuse` words the error for any other name."""

    def check(values: list[str]) -> list[str]:
        ids, known = _skill_ids(values), skills.taxonomy()
        refused = [v for v in ids if v not in known or not wanted(known[v])]
        if refused:
            raise SettingError(refuse(", ".join(refused)))
        return ids

    return check


SKILL_LISTS = {
    "skills": _skill_ids,
    "preferred_stack": _known_skills(
        lambda skill: skill.scored,
        lambda refused: t(
            "setting.preferred_unscored",
            "preferred_stack: {unscored} can never raise a score; use languages or frameworks",
            unscored=refused,
        ),
    ),
    "excluded_primary_stack": _known_skills(
        lambda skill: skill.stack,
        lambda refused: t(
            "setting.excluded_not_stack",
            "excluded_primary_stack: {refused} is not a language or platform a job's main stack names",
            refused=refused,
        ),
    ),
}


def validate(name: str, value: Any, conn: sqlite3.Connection) -> Any:
    spec = setting(name)
    name = spec.name
    try:
        clean = spec.type.dump_python(spec.type.validate_python(value), mode="json")
    except ValidationError as exc:
        raise SettingError(f"invalid value for {name}: {exc.errors()[0]['msg']}") from exc
    if name in SKILL_LISTS:
        clean = SKILL_LISTS[name](clean)
    if name == "ranking.embedding_model" and clean != embeddings.OFF:
        _check_model(clean)
    if name == "markets":
        clean = list(dict.fromkeys(clean))
        try:
            load_packs(clean)
        except PackError as exc:
            remote = "remote" in clean
            hint = " Remote jobs aren't a market: set remote to anything but onsite." if remote else ""
            raise SettingError(f"{exc}.{hint}") from exc
    if name == "sources.disabled":
        _check_scopes(clean)
    known = _known_values(name, conn)
    if known is not None:
        prefixed = name in ("sources.companies", "sources.disabled")
        values = [value.split(":", 1)[0] for value in clean] if prefixed else clean
        unknown = [value for value in values if value not in known]
        if unknown:
            raise SettingError(f"unknown {name} {unknown}; known: {', '.join(sorted(known))}")
    return clean


def _check_scopes(refs: list[str]) -> None:
    installed = discover_sources()
    for ref in refs:
        name, _, scope = ref.partition(":")
        info = installed[name].adapter.info if name in installed else None
        if info and scope and scope not in info.scopes:
            covered = ", ".join(info.scopes) or "none"
            raise SettingError(f"{name} does not cover {scope!r}; it covers: {covered}")


def _known_values(name: str, conn: sqlite3.Connection) -> set[str] | None:
    if name in ("role_families", "excluded_families"):
        return {family.id for family in all_families(taxonomy_packs(conn))}
    if name in ("sources.enabled", "sources.disabled", "sources.rate_limits"):
        return set(discover_sources())
    if name == "sources.companies":
        return {found.adapter.info.ats for found in discover_sources().values() if found.adapter.info.ats}
    return None


def active_packs(conn: sqlite3.Connection) -> list[MarketPack]:
    markets = current(conn, "markets")
    return load_packs(markets) if markets else []


def taxonomy_packs(conn: sqlite3.Connection) -> list[MarketPack]:
    """Role families come from your markets, or from every installed pack until markets are known."""
    return active_packs(conn) or installed_packs()


def watched_boards(conn: sqlite3.Connection, packs: list[MarketPack]) -> list[Company]:
    """The packs' seeded company boards, then your own (sources.companies)."""
    own = [ref.split(":", 1) for ref in current(conn, "sources.companies")]
    seeded = [company for pack in packs for company in pack.companies]
    return boards(seeded, [Company(name=slug, ats=ats, slug=slug) for ats, slug in own])


def work_mode_phrases(conn: sqlite3.Connection, packs: list[MarketPack]) -> WorkModePhrases:
    """Your own phrases, or else every active pack's, each phrase once."""
    own = current(conn, "work_mode.phrases")
    if own is not None:
        return WorkModePhrases.model_validate(own)
    return union_words(WorkModePhrases(), *(pack.work_mode_phrases for pack in packs))


def resolve(conn: sqlite3.Connection, name: str) -> tuple[str, Any, str]:
    """The layer a setting's effective value comes from, the value, and who set it (resume, user...)."""
    name = ALIASES.get(name, name)
    for layer in (*ACTIVE.get(), GLOBAL):
        row = conn.execute(
            "SELECT value, source FROM preferences WHERE field = ?", (field_key(layer, name),)
        ).fetchone()
        if row is not None and row["value"] is not None:
            return layer, json.loads(row["value"]), row["source"]
    default = setting(name).default
    return ("default", default, "default") if default is not NO_DEFAULT else (UNKNOWN, None, UNKNOWN)


def current(conn: sqlite3.Connection, name: str) -> Any:
    return resolve(conn, name)[1]


def preference_rows(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = {r["field"]: r for r in conn.execute("SELECT field, value, source FROM preferences")}
    view = {}
    for spec in PREFERENCES:
        row = rows.get(spec.name)
        if row is not None and row["value"] is not None:
            value, source = json.loads(row["value"]), row["source"]
        elif spec.default is not NO_DEFAULT:
            value, source = spec.default, "default"
        else:
            value, source = None, UNKNOWN
        view[spec.name] = {"value": spec.shown(value), "source": source}
    return view


def unknown_fields(conn: sqlite3.Connection) -> list[str]:
    return [name for name, row in preference_rows(conn).items() if row["source"] == UNKNOWN]


def _log(conn: sqlite3.Connection, name: str, old: str | None, new: str | None, source: str) -> int:
    """One preference_changes row; changes the user didn't make wait to be reported."""
    cursor = conn.execute(
        "INSERT INTO preference_changes (field, old_value, new_value, source, changed_at, reported) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (name, old, new, source, now(), source not in UNSEEN_SOURCES),
    )
    return inserted_id(cursor)


def _set_secret(store: Store, spec: Setting, value: str | None, source: str) -> int:
    source_name, field = spec.source_and_field
    old = config.get_key(store.paths, source_name, field)
    config.set_key(store.paths, source_name, field, value)
    return _log(store.conn, spec.name, spec.shown(old), spec.shown(value), source)


def stored_value(conn: sqlite3.Connection, field: str) -> str | None:
    row = conn.execute("SELECT value FROM preferences WHERE field = ?", (field,)).fetchone()
    return row["value"] if row else None


def decoded(text: str | None) -> Any:
    return None if text is None else json.loads(text)


def write_preference(
    conn: sqlite3.Connection, name: str, value: Any, source: str, evidence: list[str] | None
) -> int:
    """Store one validated value and log it, inside the caller's transaction."""
    old = stored_value(conn, name)
    new = None if value is None else json.dumps(value, ensure_ascii=False)
    conn.execute(
        "INSERT INTO preferences (field, value, source, evidence, updated_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(field) DO UPDATE SET value = excluded.value, source = excluded.source, "
        "evidence = excluded.evidence, updated_at = excluded.updated_at",
        (name, new, UNKNOWN if value is None else source, json.dumps(evidence) if evidence else None, now()),
    )
    return _log(conn, name, old, new, source)


@dataclass(frozen=True)
class Change:
    field: str
    value: Any
    change_id: int
    effect: dict[str, Any]


def set_setting(
    store: Store, name: str, value: Any, source: Source, evidence: list[str] | None = None
) -> Change:
    """Validate and store one setting, logging the change; None marks it unknown again. `name` may carry a
    layer (`profile:italy/markets`); there None unsets the override, so the layer below shows through."""
    with store.conn:
        return apply_setting(store, name, value, source, evidence)


def apply_setting(
    store: Store, name: str, value: Any, source: Source, evidence: list[str] | None = None
) -> Change:
    """set_setting inside the caller's transaction, so other writes can commit or roll back with it."""
    layer, name = split_key(name)
    spec = setting(name)
    field = field_key(layer, spec.name)
    check_layer(store.conn, layer)
    if spec.secret and layer != GLOBAL:
        raise LayerError(t("layer.secret", "API keys are global: set {name} without a layer", name=spec.name))
    clean = None if value is None else validate(spec.name, value, store.conn)
    if spec.secret:
        change_id = _set_secret(store, spec, clean, source)
    else:
        change_id = write_preference(store.conn, field, clean, source, evidence)
    effect = spec.after(store.conn) if spec.after else {}
    return Change(field, spec.shown(clean), change_id, effect)


def set_settings(store: Store, values: dict[str, Any], source: Source) -> dict[str, str]:
    """Set each value on its own, never a sensitive one (the MCP paths); returns why any was refused."""
    refused = {}
    for name, value in values.items():
        try:
            refuse_sensitive(name)
            set_setting(store, name, value, source)
        except (SettingError, LayerError) as exc:
            refused[name] = str(exc)
    return refused


def undo_change(store: Store, change_id: int) -> Change:
    """Restore the value a logged change replaced; the undo is logged as a change of its own. The check and
    the write share one write lock, so a change made in between can't be undone over."""
    store.conn.execute("BEGIN IMMEDIATE")
    with store.conn:
        row = store.conn.execute("SELECT * FROM preference_changes WHERE id = ?", (change_id,)).fetchone()
        if row is None:
            raise SettingError(t("undo.no_change", "no change {change_id}", change_id=change_id))
        layer, name = split_key(row["field"])
        spec = setting(name)
        field = field_key(layer, spec.name)
        if row["undone"]:
            raise SettingError(t("undo.done", "change {change_id} is already undone", change_id=change_id))
        if spec.secret:
            message = "API keys are not kept in the log: set the key again with wwft set"
            raise SettingError(t("undo.secret", message))
        if stored_value(store.conn, field) != row["new_value"]:
            later = store.conn.execute(
                "SELECT id FROM preference_changes WHERE field IN (?, ?) AND id > ? AND undone = 0 "
                "ORDER BY id DESC",
                (field, row["field"], change_id),
            )
            message = "{field} has changed since change {change_id}: undo change {later} first"
            ids = ", ".join(str(r["id"]) for r in later)
            raise SettingError(t("undo.later_change", message, field=field, change_id=change_id, later=ids))
        old = decoded(row["old_value"])
        new_id = write_preference(store.conn, field, old, "undo", None)
        store.conn.execute("UPDATE preference_changes SET undone = 1 WHERE id = ?", (change_id,))
        effect = spec.after(store.conn) if spec.after else {}
    return Change(field, spec.shown(old), new_id, effect)


def unreported_changes(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Changes you haven't been shown yet (made by a migration, later learned), each listed once."""
    with conn:
        rows = conn.execute(
            "UPDATE preference_changes SET reported = 1 WHERE reported = 0 "
            "RETURNING id, field, old_value, new_value, source, undone"
        ).fetchall()
    return [
        {
            "change_id": row["id"],
            "field": row["field"],
            "before": spec.shown(decoded(row["old_value"])),
            "after": spec.shown(decoded(row["new_value"])),
            "source": row["source"],
            "undo": t("change.undo", "undo_change {change_id}", change_id=row["id"]),
        }
        for row in sorted(rows, key=lambda row: row["id"])
        if not row["undone"]
        for spec in [setting(split_key(row["field"])[1])]
    ]


def parse_text(name: str, text: str) -> Any:
    return None if text.strip().lower() == UNKNOWN else setting(name).parse_text(text)


def setup_complete(conn: sqlite3.Connection) -> bool:
    return get_meta(conn, SETUP_DONE_KEY) is not None


def mark_setup_complete(conn: sqlite3.Connection) -> None:
    set_meta(conn, SETUP_DONE_KEY, now())


def keys_configured(paths: Paths) -> dict[str, bool]:
    return {
        spec.name: config.get_key(paths, *spec.source_and_field) is not None
        for spec in SETTINGS.values()
        if spec.secret
    }
