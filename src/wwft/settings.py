"""Every setting wwft keeps, one logged write path for all of them, and the setup gate."""

import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, TypeAdapter, ValidationError

from wwft import config, embeddings, skills
from wwft.db import get_meta, now, open_db, set_meta
from wwft.extract import CODE_BY_NAME, cefr_level
from wwft.packs import MarketPack, PackError, WorkModePhrases, all_families, installed_packs, load_packs
from wwft.paths import Paths, resolve_paths
from wwft.sources import REMOTE_SCOPE, discover_sources

Source = Literal["resume", "user"]
UNKNOWN = "unknown"
REDACTED = "<redacted>"
SETUP_DONE_KEY = "setup_completed_at"

Remote = Literal["onsite", "hybrid", "remote", "any"]
Cefr = Literal["A1", "A2", "B1", "B2", "C1", "C2", "native"]
NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
CompanyRef = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]+:[A-Za-z0-9._-]+$")]
SourceRef = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z][a-z0-9_]*(:[a-z]+)?$")]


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
    language: Annotated[str, StringConstraints(pattern=r"^[a-z]{2}$")]
    level: Cefr


class SalaryFloor(BaseModel):
    amount: int = Field(gt=0)
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


def _items(text: str) -> list[str]:
    return [item.strip() for item in text.split(",") if item.strip()]


def _language_code(name: str) -> str:
    name = name.strip().lower()
    code = name if re.fullmatch(r"[a-z]{2}", name) else CODE_BY_NAME.get(name)
    if code is None:
        raise SettingError(f"unknown language {name!r}: use a two-letter code such as it or en")
    return code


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


def _rates(text: str) -> dict[str, float]:
    pairs = [item.split("=", 1) for item in _items(text)]
    try:
        return {name.strip(): float(rate) for name, rate in pairs}
    except ValueError as exc:
        raise SettingError("write rate limits as source=calls per minute, e.g. adzuna=30, lever=10") from exc


def _phrases(text: str) -> dict[str, list[str]]:
    parts = [part.split(":", 1) for part in text.split(";") if part.strip()]
    if any(len(part) != 2 for part in parts):
        raise SettingError("write phrases per work mode, e.g. remote: full remote, da remoto; hybrid: ibrido")
    return {mode.strip(): _items(words) for mode, words in parts}


@dataclass(frozen=True)
class Setting:
    name: str
    help: str
    type: TypeAdapter[Any]
    parse_text: Callable[[str], Any]
    secret: bool = False

    @property
    def source_and_field(self) -> tuple[str, str]:
        _, source, field = self.name.split(".")
        return source, field


SETTINGS: dict[str, Setting] = {
    s.name: s
    for s in (
        Setting("markets", "country packs, comma separated, e.g. it", TypeAdapter(list[NonEmpty]), _items),
        Setting("role_families", "role family ids, comma separated", TypeAdapter(list[NonEmpty]), _items),
        Setting(
            "skills",
            "languages, frameworks and tools you know, comma separated",
            TypeAdapter(list[NonEmpty]),
            _items,
        ),
        Setting("locations", "cities or regions, comma separated", TypeAdapter(list[NonEmpty]), _items),
        Setting("remote", "onsite, hybrid, remote or any", TypeAdapter(Remote), str.strip),
        Setting("salary_floor", "yearly gross, e.g. 60000 EUR", TypeAdapter(SalaryFloor), _salary),
        Setting(
            "spoken_languages",
            "language and CEFR level or native, e.g. it native, english C1",
            TypeAdapter(list[SpokenLanguage]),
            _languages,
        ),
        Setting("deal_breakers", "things to avoid, comma separated", TypeAdapter(list[NonEmpty]), _items),
        Setting("embedding_model", "ranking model, or off", TypeAdapter(NonEmpty), str.strip),
        Setting(
            "enabled_sources",
            "third-party sources to switch on, comma separated",
            TypeAdapter(list[NonEmpty]),
            _items,
        ),
        Setting(
            "disabled_sources",
            "sources to switch off, or source:country for one country, e.g. adzuna:it",
            TypeAdapter(list[SourceRef]),
            _items,
        ),
        Setting(
            "rate_limits",
            "calls per minute per source, e.g. adzuna=30",
            TypeAdapter(dict[NonEmpty, Annotated[float, Field(gt=0)]]),
            _rates,
        ),
        Setting(
            "work_mode_phrases",
            "wording that marks a job remote or hybrid, replacing the market packs' lists",
            TypeAdapter(WorkModePhrases),
            _phrases,
        ),
        Setting(
            "companies",
            "extra company boards as ats:slug, comma separated",
            TypeAdapter(list[CompanyRef]),
            _items,
        ),
        Setting("sources.adzuna.app_id", "Adzuna app id", TypeAdapter(NonEmpty), str.strip, secret=True),
        Setting("sources.adzuna.app_key", "Adzuna app key", TypeAdapter(NonEmpty), str.strip, secret=True),
    )
}
PREFERENCES = [s for s in SETTINGS.values() if not s.secret]
# markets has no default: it comes from your locations or you, never assumed.
DEFAULTS: dict[str, Any] = {
    "embedding_model": embeddings.DEFAULT_MODEL,
    "enabled_sources": [],
    "disabled_sources": [],
    "rate_limits": {},
    "work_mode_phrases": None,
    "companies": [],
}


def setting(name: str) -> Setting:
    if name not in SETTINGS:
        raise SettingError(f"unknown setting {name!r}; known: {', '.join(SETTINGS)}")
    return SETTINGS[name]


def validate(name: str, value: Any, conn: sqlite3.Connection) -> Any:
    spec = setting(name)
    try:
        clean = spec.type.dump_python(spec.type.validate_python(value), mode="json")
    except ValidationError as exc:
        raise SettingError(f"invalid value for {name}: {exc.errors()[0]['msg']}") from exc
    if name == "skills":
        clean = list(dict.fromkeys(skills.canonical(value) for value in clean))
    if name == "embedding_model" and clean not in embeddings.supported_models():
        raise SettingError(
            f"unknown model {clean!r}; use off, {embeddings.DEFAULT_MODEL} or {embeddings.E5_SMALL}"
        )
    if name == "markets":
        try:
            load_packs(clean)
        except PackError as exc:
            hint = " Remote jobs aren't a market: set remote to remote or any." if "remote" in clean else ""
            raise SettingError(f"{exc}.{hint}") from exc
    if name == "disabled_sources":
        _check_scopes(clean)
    known = _known_values(name, conn)
    if known is not None:
        prefixed = name in ("companies", "disabled_sources")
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
        if info and scope and scope not in info.countries and not (info.remote and scope == REMOTE_SCOPE):
            covered = [*info.countries, *([REMOTE_SCOPE] if info.remote else [])]
            raise SettingError(f"{name} does not cover {scope!r}; it covers: {', '.join(covered) or 'none'}")


def _known_values(name: str, conn: sqlite3.Connection) -> set[str] | None:
    if name == "role_families":
        return {family.id for family in all_families(taxonomy_packs(conn))}
    if name in ("enabled_sources", "disabled_sources", "rate_limits"):
        return set(discover_sources())
    if name == "companies":
        return {found.adapter.info.ats for found in discover_sources().values() if found.adapter.info.ats}
    return None


def active_packs(conn: sqlite3.Connection) -> list[MarketPack]:
    markets = current(conn, "markets")
    return load_packs(markets) if markets else []


def taxonomy_packs(conn: sqlite3.Connection) -> list[MarketPack]:
    """Role families come from your markets, or from every installed pack until markets are known."""
    return active_packs(conn) or installed_packs()


def current(conn: sqlite3.Connection, name: str) -> Any:
    row = conn.execute("SELECT value FROM preferences WHERE field = ?", (name,)).fetchone()
    if row is None or row["value"] is None:
        return DEFAULTS.get(name)
    return json.loads(row["value"])


def preference_rows(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = {r["field"]: r for r in conn.execute("SELECT field, value, source FROM preferences")}
    view = {}
    for spec in PREFERENCES:
        row = rows.get(spec.name)
        if row is not None and row["value"] is not None:
            view[spec.name] = {"value": json.loads(row["value"]), "source": row["source"]}
        elif spec.name in DEFAULTS:
            view[spec.name] = {"value": DEFAULTS[spec.name], "source": "default"}
        else:
            view[spec.name] = {"value": None, "source": UNKNOWN}
    return view


def unknown_fields(conn: sqlite3.Connection) -> list[str]:
    return [name for name, row in preference_rows(conn).items() if row["source"] == UNKNOWN]


def _log(conn: sqlite3.Connection, name: str, old: str | None, new: str | None, source: str) -> None:
    conn.execute(
        "INSERT INTO preference_changes (field, old_value, new_value, source, changed_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (name, old, new, source, now()),
    )


def _set_secret(store: Store, spec: Setting, value: str | None, source: str) -> None:
    source_name, field = spec.source_and_field
    old = config.get_key(store.paths, source_name, field)
    config.set_key(store.paths, source_name, field, value)
    with store.conn:
        _log(store.conn, spec.name, REDACTED if old else None, REDACTED if value else None, source)


def _set_preference(
    conn: sqlite3.Connection, name: str, value: Any, source: Source, evidence: list[str] | None
) -> None:
    row = conn.execute("SELECT value FROM preferences WHERE field = ?", (name,)).fetchone()
    old = row["value"] if row else None
    new = None if value is None else json.dumps(value, ensure_ascii=False)
    with conn:
        conn.execute(
            "INSERT INTO preferences (field, value, source, evidence, updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(field) DO UPDATE SET value = excluded.value, source = excluded.source, "
            "evidence = excluded.evidence, updated_at = excluded.updated_at",
            (
                name,
                new,
                UNKNOWN if value is None else source,
                json.dumps(evidence) if evidence else None,
                now(),
            ),
        )
        _log(conn, name, old, new, source)


def set_setting(
    store: Store, name: str, value: Any, source: Source, evidence: list[str] | None = None
) -> Any:
    """Validate and store one setting, logging the change; None marks it unknown again."""
    spec = setting(name)
    clean = None if value is None else validate(name, value, store.conn)
    if spec.secret:
        _set_secret(store, spec, clean, source)
    else:
        _set_preference(store.conn, name, clean, source, evidence)
    return clean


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
