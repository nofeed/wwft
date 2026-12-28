"""search_jobs: plan which sources run, fetch them in parallel, filter locally, and say what was set aside."""

import asyncio
import json
import logging
import re
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, get_args

import httpx

from wwft import config, filtered, jobs, lists, pipeline, verify
from wwft.budget import RecordingClient, last_fetch, latest_fetch, open_http, record_fetch, source_budget
from wwft.claims import normalize, phrase_pattern
from wwft.companies import legal_forms
from wwft.contracts import ReasonCode, ResultRow, SearchFilters, SetAside
from wwft.db import now, pop_notices
from wwft.eligibility import (
    Places,
    Region,
    country_name,
    hiring_places,
    hiring_verdict,
    region_verdict,
    split_zone,
    zone_overlap,
)
from wwft.employers import Employer, ats_listings, employer_stage
from wwft.extraction.models import Practical
from wwft.extraction.region import CLEAR
from wwft.extraction.salary import pay_country
from wwft.extraction.stage import extract_stage
from wwft.hard_filters import Rules, main_stack, measured_or_flag, named
from wwft.languages import LANGUAGES
from wwft.layers import layers_for, using
from wwft.messages import Message, t
from wwft.onboarding import markets_from_locations, prefill_skills
from wwft.packs import (
    Company,
    MarketPack,
    RoleFamily,
    WorkModePhrases,
    all_families,
    family_hits,
    groups_of,
    installed_ids,
    installed_packs,
    none_installed,
    pack_place_name,
    place_names,
    wanted_locations,
    with_subfamilies,
)
from wwft.packs.localities import Gazetteer
from wwft.pipeline import STAGE_ORDER, Candidate, PipelineContext, set_aside_counts, stage
from wwft.rank import ACCEPTED_WORK_MODES, Commute, mode_acts
from wwft.scoring import commute, score_stage
from wwft.settings import (
    SETTINGS,
    SettingError,
    Store,
    active_packs,
    current,
    unreported_changes,
    watched_boards,
    work_mode_phrases,
)
from wwft.sources import (
    PERIOD_WORDS,
    REMOTE_SCOPE,
    SOURCE_ERRORS,
    Filter,
    Installed,
    Job,
    NormaliseContext,
    RateLimited,
    SearchQuery,
    SourceAdapter,
    SourceInfo,
    installed_infos,
    load_sources,
    market_of,
    normalise_context,
    office_option,
    source_name,
    work_mode_note,
)

SOURCE_TIMEOUT_SECONDS = 10  # one request
SOURCE_TOTAL_SECONDS = 20  # all of a source's requests: after it, an adapter returns what it has
COMPANY_BOARDS = "company boards"
NO_COVERAGE = "no coverage declared"
FILTER_FIELDS: tuple[Filter, ...] = get_args(Filter)
SCORED = STAGE_ORDER[: STAGE_ORDER.index("score") + 1]  # match_job stops before verify
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Task:
    adapter: type[SourceAdapter]
    scope: str
    company: Company | None = None


@dataclass(frozen=True)
class Switches:
    markets: set[str]
    remote_market: bool
    enabled: set[str]
    disabled: set[str]
    companies: list[Company]


def _switches(store: Store, packs: list[MarketPack]) -> Switches:
    return Switches(
        markets={pack.country.lower() for pack in packs},
        remote_market=current(store.conn, "remote") != "onsite",
        enabled=set(current(store.conn, "sources.enabled")),
        disabled=set(current(store.conn, "sources.disabled")),
        companies=watched_boards(store.conn, packs),
    )


def _source_off(name: str, found: Installed, switches: Switches, missing: list[str]) -> str | None:
    if name in switches.disabled:
        return t("source.off.disabled", "off: in sources.disabled")
    if found.origin == "third-party" and name not in switches.enabled:
        return t("source.off.third_party", "off: third-party, add it to sources.enabled to switch it on")
    if missing:
        keys = ", ".join(f"sources.{name}.{field}" for field in missing)
        return t("source.needs_key", "needs key: {keys}", keys=keys)
    return None


def _scope_state(name: str, info: SourceInfo, scope: str, switches: Switches) -> str:
    market = market_of(scope)
    off = next((s for s in (market, scope) if f"{name}:{s}" in switches.disabled), None)
    if off:
        return t("source.off.scope", "off for {scope}: in sources.disabled", scope=off)
    if market != REMOTE_SCOPE and market not in switches.markets:
        return "not in your markets"
    if scope.endswith(REMOTE_SCOPE) and not switches.remote_market:
        return "remote market is off: set remote to anything but onsite"
    return "active"


def _source_row(name: str, found: Installed, state: str) -> dict[str, Any]:
    info = found.adapter.info
    return {
        "source": name,
        "name": info.name,
        "status": state,
        "origin": found.origin,
        "version": found.version,
        "legality": info.legality,
        "terms_url": info.terms_url,
        "attribution": info.attribution,
    }


def plan(store: Store, packs: list[MarketPack]) -> tuple[list[Task], dict[str, list[dict[str, Any]]]]:
    """The fetches to run, and every source by country (or remote, or company boards): active or why not."""
    switches = _switches(store, packs)
    tasks: list[Task] = []
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    installed, rejected = load_sources()
    for entry, reason in rejected.items():
        state = t("source.off.rejected", "off: not loaded, {reason}", reason=reason)
        groups[NO_COVERAGE].append({"source": entry, "status": state})
    for name, found in sorted(installed.items()):
        info = found.adapter.info
        missing = [field for field in info.key_fields if not config.get_key(store.paths, name, field)]
        off = _source_off(name, found, switches, missing)
        for scope in info.scopes:
            state = off or _scope_state(name, info, scope, switches)
            last = latest_fetch(store.conn, name, scope)
            groups[scope].append(_source_row(name, found, state) | {"last_fetch": last})
            tasks += [Task(found.adapter, scope)] if state == "active" else []
        if not info.scopes and not info.ats:
            groups[NO_COVERAGE].append(_source_row(name, found, off or NO_COVERAGE))
        if info.ats:
            boards = [company for company in switches.companies if company.ats == info.ats]
            state = off or ("active" if boards else f"no {info.ats} companies configured")
            groups[COMPANY_BOARDS].append(
                _source_row(name, found, state) | {"companies": [c.slug for c in boards]}
            )
            tasks += [Task(found.adapter, c.slug, c) for c in boards] if state == "active" else []
    return tasks, dict(groups)


def _is_fresh(interval: timedelta | None, fetched_at: str | None) -> bool:
    if interval is None or fetched_at is None:
        return False
    return datetime.now(UTC) - datetime.fromisoformat(fetched_at) < interval


@dataclass(frozen=True)
class Context:
    store: Store
    http: httpx.AsyncClient
    query: SearchQuery
    phrases: WorkModePhrases
    legal_forms: frozenset[str]
    gender_forms: re.Pattern[str]
    rate_limits: dict[str, float]
    max_wait: float
    active_filters: frozenset[str]
    remote_words: dict[str, list[str]]  # market -> the words its pack searches remote jobs by


def _max_locations(store: Store, source: str) -> int | None:
    name = f"sources.{source}.max_locations_per_search"
    return current(store.conn, name) if name in SETTINGS else None


def _approximate(info: SourceInfo, scope: str, query: SearchQuery, ctx: Context) -> list[str]:
    """Filters this source can't apply itself (wwft applies them locally)."""
    missing = set(ctx.active_filters - info.filters_for(scope))
    if query.max_locations is not None and len(query.locations) > query.max_locations:
        missing.add("locations")
    return sorted(missing)


def _scoped(task: Task, ctx: Context) -> tuple[SearchQuery, NormaliseContext]:
    info = task.adapter.info
    update: dict[str, Any] = {
        "country": market_of(task.scope),
        "company": task.company,
        "max_locations": _max_locations(ctx.store, info.id),
    }
    if task.scope != market_of(task.scope):  # one country's remote jobs: no place, no role keywords
        update |= {
            "locations": [],
            "keywords": [],
            "remote_words": ctx.remote_words.get(market_of(task.scope), []),
        }
    query = ctx.query.model_copy(update=update)
    return query, normalise_context(info, query)


async def _listings(
    adapter: SourceAdapter, query: SearchQuery, normalise: NormaliseContext, phrases: WorkModePhrases
) -> tuple[list[Job], Counter[str]]:
    """The source's jobs, skipping (and logging by id, never its text) any record that doesn't normalise."""
    listings, skipped = [], Counter[str]()
    for raw in await adapter.search(query):
        try:
            job = jobs.with_stated_zone(adapter.normalise(raw, normalise))
            listings.append(jobs.tag_work_mode(job, phrases))
        except (LookupError, TypeError, ValueError, AttributeError) as exc:
            # a bad record: skip it, keep the rest
            skipped[type(exc).__name__] += 1
            log.warning("%s: skipped record %s (%s)", adapter.info.id, raw.get("id"), type(exc).__name__)
    return listings, skipped


async def _fetch_source(task: Task, ctx: Context, started: str) -> dict[str, Any]:
    info = task.adapter.info
    query, normalise = _scoped(task, ctx)
    approximate = {"approximate": _approximate(info, task.scope, query, ctx)}
    partial_note = t("source.partial_paging", "partial: rate limit")
    interval, fetched_at = info.feed_interval, last_fetch(ctx.store.conn, info.id, task.scope)
    if _is_fresh(interval, fetched_at):
        return {"status": "cached"} | approximate
    # A feed source that can't be fetched now still shows the jobs of a recent fetch, a partial one too.
    stored_at = last_fetch(ctx.store.conn, info.id, task.scope, ("ok", "partial"))
    stored = {"served": "stored"} | approximate if interval and _is_fresh(verify.RECHECK, stored_at) else {}
    stored |= {"partial": partial_note} if stored and stored_at != fetched_at else {}
    budget = source_budget(ctx.store.conn, info, ctx.rate_limits)
    wait = (budget.next_slot() - datetime.now(UTC)).total_seconds()
    if wait > ctx.max_wait:
        until = budget.next_slot().isoformat(timespec="seconds")
        message = t("source.rate_limited", "rate limited until {until}", until=until)
        return {"status": "rate_limited", "until": until, "note": message} | approximate | stored
    await asyncio.sleep(max(wait, 0))
    client = RecordingClient(ctx.http, budget, task.scope, SOURCE_TIMEOUT_SECONDS, SOURCE_TOTAL_SECONDS)
    keys = config.source_keys(ctx.store.paths, info.id, info.key_fields)
    try:
        listings, skipped = await _listings(task.adapter(keys, client), query, normalise, ctx.phrases)
    except RateLimited as exc:
        record_fetch(ctx.store.conn, info.id, task.scope, "rate_limited", started)
        note = t("source.refused", "rate limited until {until}; nothing saved", until=exc.until)
        return {"status": "rate_limited", "until": exc.until, "note": note} | stored
    except SOURCE_ERRORS as exc:
        record_fetch(ctx.store.conn, info.id, task.scope, "failed", started)
        # The type, never the message or a traceback: an HTTP error carries the request URL and its API key.
        code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        return {"status": "failed", "error": type(exc).__name__ + (f" {code}" if code else "")} | stored
    keyed = [(jobs.dedupe_key(job, ctx.legal_forms, ctx.gender_forms), job) for job in listings]
    jobs.save_listings(ctx.store.conn, info, keyed, task.scope, started)
    status = "partial" if client.stopped_short else "ok"
    record_fetch(ctx.store.conn, info.id, task.scope, status, started)
    report: dict[str, Any] = {"status": "fetched" if status == "ok" else "partial", "count": len(listings)}
    report |= {"note": partial_note} if status == "partial" else {}
    report |= {"skipped": dict(skipped)} if skipped else {}
    return report | approximate


async def _run(task: Task, ctx: Context) -> dict[str, Any]:
    """Fetch one source and scope; any failure becomes this source's status, never the search's."""
    info = task.adapter.info
    started = now()
    try:
        return {"source": info.id, "scope": task.scope} | await _fetch_source(task, ctx, started)
    except Exception as exc:  # a plugin bug: the traceback goes to the log, the type to the user
        log.exception("%s failed", info.id)
        record_fetch(ctx.store.conn, info.id, task.scope, "failed", started)
        return {"source": info.id, "scope": task.scope, "status": "failed", "error": type(exc).__name__}


def _apply_preferences(store: Store, filters: SearchFilters) -> tuple[SearchFilters, dict[str, Any]]:
    applied: dict[str, Any] = {}
    for field in ("role_families", "locations", "remote"):
        saved = current(store.conn, field)
        if getattr(filters, field) is None and saved:
            applied[field] = saved
    update = dict(applied)
    floor = current(store.conn, "salary_floor")
    if filters.salary_min is None and floor:
        applied["salary_floor"] = floor
        update |= {"salary_min": floor["amount"], "currency": floor["currency"]}
    return filters.model_copy(update=update), applied


_RESERVED = frozenset({"l68", "l68_art1", "l68_art18"})  # "open_also" never restricts
_PRACTICAL: dict[Practical, str] = {
    "driving_licence": "a driving licence",
    "own_car": "your own car",
    "shifts": "shift work",
    "nights_weekends": "nights or weekends",
    "travel": "work travel",
    "on_call_duty": "on-call duty",
}
_PAYS = "job.asks_candidate_to_pay"
AD_TEXT_UNAVAILABLE = (
    "Not checked: {source} shares only a summary of this ad, so spoken languages, experience, stack and "
    "seniority were not checked. Open the ad to check."
)


@dataclass
class Judge:
    filters: SearchFilters
    families: list[Any]
    work_rights: list[str]  # empty: no remote job is set aside for its region
    places: Places
    query_ids: set[int] | None
    skills: set[str]
    today: date
    commute: Commute | None  # with it, a job within your commute is not outside your locations
    implied_languages: dict[str, list[str]]  # country: the languages its market pack implies
    rules: Rules
    markets: set[str]  # the active markets' countries
    gazetteer: Gazetteer
    named_country: str = "markets"  # remote.named_country
    respect_regions: bool = True  # off: a restricted region is shown, still flagged when unrecognised
    local_offset: float = 0  # your UTC offset in hours
    min_overlap_hours: int | None = None  # None: remote.timezone_overlap_check is off

    def verdict(self, job: dict[str, Any]) -> tuple[list[Message], list[Message]]:
        """Every reason it is set aside, the deciding one first, and the flags it is shown with."""
        flags: list[Message] = []
        if job["disagree"]:
            fields = ", ".join(job["disagree"])
            flags.append(Message.of("job.sources_disagree", "sources disagree: {fields}", fields=fields))
        checks = (
            self._region,
            self._zone,
            self._note,
            self._query,
            self._family,
            self._stack,
            self._work_mode,
            self._location,
            *self.rules.checks(),
            self._age,
            self._reserved,
            self._practical,
            self._compliance,
            self._implied_language,
        )
        return [reason for check in checks if (reason := check(job, flags))], flags

    def _region(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        if job["remote"] != "remote" or not self.work_rights:
            return None
        if self.named_country == "markets":
            return self._hiring_country(job, flags)
        # Open when any listing that states a region is open to you; each region stays as evidence.
        stated = (listing["fields"].get("hiring_region") for listing in job["listings"])
        regions = [region.strip() for region in stated if region and region.strip()]
        if not regions:  # a listing that states no region never outvotes one that restricts
            return None
        verdicts: dict[Region, list[str]] = {}
        for region in regions:
            verdicts.setdefault(region_verdict(region, self.work_rights, self.places), []).append(region)
        if "open" in verdicts:
            return None
        verdict: Region = "unrecognised" if "unrecognised" in verdicts else "restricted"
        return self._region_reason(verdict, "; ".join(dict.fromkeys(verdicts[verdict])), flags)

    def _region_reason(self, verdict: Region, quote: str, flags: list[Message]) -> Message | None:
        if verdict == "unrecognised":
            flags.append(Message.of("job.region_unrecognised", "hiring region not recognised", quote))
        if verdict != "restricted" or not self.respect_regions:
            return None
        return Message.of("job.region_restricted", "region restricted", quote)

    def _hiring_country(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        """Every place the listings and the ad's wording name, read as one."""
        listings = [listing["fields"] for listing in job["listings"]]
        wordings = [w for w in job["extraction"].region_restrictions if not self.places.negated(w.value)]
        said = [w for w in wordings if self.places.named(w.value) or self._in_market(w.value, None)]
        countries = {(fields.get("country") or "").lower() for fields in listings} & self.places.covers.keys()
        stated = [("; ".join(self._named_places(fields)), fields.get("country")) for fields in listings]
        quote = "; ".join(
            dict.fromkeys(filter(None, [*(text for text, _ in stated), *(w.value for w in said)]))
        )
        places = [*stated, *((w.value, None) for w in said)]
        if countries & self.markets or any(self._in_market(*place) for place in places):
            return None
        named = {*self.places.named(quote), *countries}
        by_source = "; ".join(text for text, _ in stated)
        verdict = hiring_verdict(by_source, named, self.markets, self.work_rights, self.places)
        if verdict != "elsewhere":
            reason = self._region_reason(verdict, quote, flags)
        elif self.respect_regions:
            country = ", ".join(sorted(map(country_name, named)))
            reason = Message.of("job.remote_named_country", "hires in {country}", quote, country=country)
        else:
            return None
        sure = any(self.places.named(text) for text, _ in stated) or any(w.confidence == CLEAR for w in said)
        return reason and measured_or_flag(reason, bool(countries) or sure, flags)

    def _in_market(self, text: str, country: str | None) -> bool:
        """The text names one of your markets or a place in one. A town alone gives way to the country its
        source states: "Cologne" is also a town near Bergamo."""
        text = self.places.affirmed(text)
        if self.markets.intersection(self.places.named(text)):
            return True
        parts = set(self.places.parts(self.places.without_foreign_towns(text, self.markets)))
        return any(map(self.gazetteer.names_place, parts)) and not (
            country and len(parts) == 1 and not self.places.named(text)
        )

    def _named_places(self, fields: dict[str, Any]) -> list[str]:
        """A listing's stated region and locations, without time zones, office options and bare "Remote"."""
        locations = [w for w in (fields.get("location") or "").split(" · ") if not office_option(w)]
        found = (split_zone(text)[0] for text in [fields.get("hiring_region"), *locations])
        return [text for text in found if text and (self.places.named(text) or self.places.has_unnamed(text))]

    def _zone(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        if job["remote"] != "remote" or self.min_overlap_hours is None:
            return None
        zones = (listing["fields"].get("stated_zone") for listing in job["listings"])
        stated = "; ".join(dict.fromkeys(zone for zone in zones if zone))
        hours = zone_overlap(stated, self.local_offset) if stated else None
        if hours is not None and hours < self.min_overlap_hours:
            message = "{hours:g} h of working-hour overlap with you"
            flags.append(Message.of("job.timezone_overlap_low", message, stated, hours=hours))
        return None

    def _note(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        if job["remote"] != "remote":
            return None
        notes = (work_mode_note(listing["fields"].get("location")) for listing in job["listings"])
        note = next((note for note in notes if note), None)
        if note == "hybrid":
            flags.append(Message.of("job.hybrid_option", "remote, hybrid option"))
        elif note:
            place = note.removeprefix("office:")
            flags.append(Message.of("job.office_option", "office option: {place}", place=place))
        return None

    def _query(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        if self.query_ids is None or job["id"] in self.query_ids:
            return None
        return Message.of("job.no_query_match", "does not match the query")

    def _family(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        hits = {family_id for _, family_id, _ in family_hits(job["title"], self.families)}
        if hits and hits <= with_subfamilies(self.rules.excluded_families, self.families):
            return Message.of("job.excluded_role_family", "a role family you excluded")
        if not self.filters.role_families:
            return None
        wanted = with_subfamilies(self.filters.role_families, self.families)
        if hits & wanted:
            return None
        if not hits or hits & groups_of(wanted, self.families):
            flags.append(Message.of("job.family_unclear", "role family unclear"))
            return None
        return Message.of("job.other_family", "other role family")

    def _stack(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        if not self.skills:
            return None
        needed = main_stack(job)
        if not needed or needed & self.skills:
            return None
        return Message.of("job.needs_stack", "needs {stack}, not on your resume", stack=named(needed))

    def _work_mode(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        accepted = ACCEPTED_WORK_MODES.get(self.filters.remote or "any")
        if accepted is None:
            return None
        if job["remote"] == "unknown":
            flags.append(Message.of("job.work_mode_unknown", "work mode not stated"))
            return None
        if job["remote"] in accepted:
            return None
        reason = Message.of("job.work_mode", "not {modes}", modes=" or ".join(sorted(accepted)))
        return measured_or_flag(reason, mode_acts(job), flags)

    def _location(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        if not self.filters.locations or job["remote"] == "remote":
            return None
        if not job["location"]:
            flags.append(Message.of("job.location_unknown", "location not stated"))
            return None
        where = normalize(job["location"])
        named = any(phrase_pattern(p).search(where) for p in self.filters.locations)
        near = self.commute is not None and self.commute.reaches(job["location"])
        return None if named or near else Message.of("job.outside_locations", "outside your locations")

    def _age(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        days = self.filters.posted_within_days
        if days is None:
            return None
        old = date.fromisoformat(jobs.age_day(job)) < self.today - timedelta(days=days)
        return Message.of("job.too_old", "more than {days} days old", days=days) if old else None

    def _reserved(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        """Flag only (R2), the same whatever your profile says; once measured, "no" sets it aside."""
        found = job["extraction"].reserved_category
        if found and found.value in _RESERVED:
            flags.append(
                Message.of(
                    "job.reserved_category_unknown",
                    "reserved for the protected categories (L. 68/99)",
                    found.quote,
                )
            )
        return None

    def _practical(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        """Flag only: the spec gives these no filter or score effect."""
        found = job["extraction"]
        asked = [(_PRACTICAL[item.value], item.quote) for item in found.practical]
        asked += [(item.value, item.quote) for item in found.certificates]
        for requirement, quote in asked:
            flags.append(
                Message.of(
                    "job.practical_requirement", "asks for {requirement}", quote, requirement=requirement
                )
            )
        return None

    def _compliance(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        """Flags only (finding 19)."""
        for issue in job["extraction"].compliance:
            flags.append(
                Message.of(
                    "job.asks_candidate_to_pay",
                    "asks the candidate to pay, a common sign of a scam",
                    issue.quote,
                )
                if f"job.{issue.value}" == _PAYS
                else Message.of("job.may_not_comply", "may not comply with employment law", issue.quote)
            )
        return None

    def _implied_language(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        """Flag only (8): an onsite or hybrid job stating no language, in a market that implies one."""
        if (
            job["remote"] not in ("onsite", "hybrid")
            or not job["description"]
            or job["extraction"].spoken_languages
        ):
            return None
        for code in self.implied_languages.get(pay_country(job) or "", []):
            language = LANGUAGES[code][0]
            flags.append(
                Message.of(
                    "job.italian_likely_required", "{language} likely required, not stated", language=language
                )
            )
        return None


def _links(job: dict[str, Any], sources: dict[str, SourceInfo]) -> list[dict[str, str]]:
    """The employer's ATS posting first, as the link to apply; an aggregator is then where it was found."""
    ats = [item for item, _ in ats_listings(job, sources)]
    others = [item for item in job["listings"] if item not in ats]

    def name(item: dict[str, Any]) -> str:
        found = jobs.credit(item, sources) or source_name(item["source"], sources)
        return t("search.found_via", "found via {source}", source=found) if ats and item in others else found

    return [{"name": name(item), "url": item["url"]} for item in ats + others]


def _checked(job: dict[str, Any]) -> dict[str, Any]:
    """The employer and verification fields; a stage still a pass-through leaves its part out."""
    employer: Employer | None = job.get("employer")
    if employer is None:
        return {"company": job["company"]}
    return verify.shown_fields(job.get("verification"), employer) | employer.shown_fields()


def _row(job: dict[str, Any], flags: list[Message], sources: dict[str, SourceInfo]) -> dict[str, Any]:
    source = ", ".join(dict.fromkeys(source_name(item["source"], sources) for item in job["listings"]))
    if not job["description"]:  # checked here, where the source's name is known
        flags = [Message.of("job.ad_text_unavailable", AD_TEXT_UNAVAILABLE, source=source), *flags]
    salary = None
    pay = (job["salary_min"], job["salary_max"])
    if any(pay):
        low, high = (f"{amount:.0f}" if amount else "?" for amount in pay)
        period = PERIOD_WORDS.get(job["pay_period"])
        salary = " ".join(filter(None, (f"{low}-{high}", job["currency"], period)))
        if period is None:
            paying = tuple(job[name] for name in jobs.PAY)
            paid = (i["source"] for i in job["listings"] if tuple(map(i["fields"].get, jobs.PAY)) == paying)
            salary = t(
                "search.pay_unchecked",
                "Pay on {source}: {low} - {high} (unit not stated, open the ad to check)",
                source=", ".join(dict.fromkeys(source_name(name, sources) for name in paid)),
                low=low,
                high=high,
            )
    return {
        "id": job["id"],
        "title": job["title"],
        "location": job["location"],
        "country": job["country"],
        "remote": job["remote"],
        "work_mode_evidence": job["remote_evidence"],
        "salary": salary,
        "date": jobs.dates(job, sources)[0].render(),
        "sources": _links(job, sources),
        "flags": [flag.render() for flag in flags],
    } | _checked(job)


def _keywords(families: list[RoleFamily], filters: SearchFilters) -> list[str]:
    """Keywords of the chosen families; a saved family no installed pack knows any more is skipped."""
    chosen = set(filters.role_families or [])
    return [word for family in families if family.id in chosen for word in family.keywords]


def _check_families(filters: SearchFilters, families: list[RoleFamily]) -> None:
    known = {family.id for family in families}
    unknown = [family_id for family_id in filters.role_families or [] if family_id not in known]
    if unknown:
        message = "unknown role_families {unknown}; known: {known}"
        raise SettingError(
            t("search.unknown_family", message, unknown=unknown, known=", ".join(sorted(known)))
        )


def _markets_or_ask(store: Store) -> list[MarketPack]:
    packs = active_packs(store.conn)
    if packs:
        return packs
    if not installed_ids():
        raise SettingError(none_installed())
    suggested, _ = markets_from_locations(store.conn)
    hint = f" Your locations suggest: {', '.join(suggested)}." if suggested else ""
    raise SettingError(f"Which countries should wwft search? Set markets (e.g. it).{hint}")


def _wanted_places(filters: SearchFilters, packs: list[MarketPack]) -> tuple[list[str], list[str]]:
    wanted = wanted_locations(filters.locations or [], packs)
    asked = {normalize(n): n for where in wanted for n in pack_place_name(where, packs)}
    return list(asked.values()), [n for where in wanted for n in place_names(where, packs)]


def _active_filters(filters: SearchFilters) -> frozenset[str]:
    return frozenset(f for f in FILTER_FIELDS if getattr(filters, f) not in (None, "", [], "any"))


async def _fetch(
    store: Store, filters: SearchFilters, packs: list[MarketPack], families: list[RoleFamily]
) -> list[dict[str, Any]]:
    tasks, _ = plan(store, packs)
    where, _ = _wanted_places(filters, packs)
    if filters.sources is not None:
        tasks = [task for task in tasks if task.adapter.info.id in filters.sources]
    query = SearchQuery(
        query=filters.query,
        keywords=_keywords(families, filters),
        posted_within_days=filters.posted_within_days,
        locations=where,
    )
    async with open_http(SOURCE_TIMEOUT_SECONDS) as http:
        ctx = Context(
            store,
            http,
            query,
            work_mode_phrases(store.conn, packs),
            legal_forms(packs),
            jobs.gender_forms(installed_packs()),
            current(store.conn, "sources.rate_limits"),
            current(store.conn, "sources.max_wait_seconds"),
            _active_filters(filters.model_copy(update={"locations": where})),
            {pack.id: pack.remote_search_words for pack in packs},
        )
        async with asyncio.TaskGroup() as group:
            running = [group.create_task(_run(task, ctx)) for task in tasks]
    return [task.result() for task in running]


def _fresh_since(store: Store) -> str:
    minutes = current(store.conn, "search.page_cache_minutes")
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat(timespec="microseconds")


def _save_page(store: Store, body: dict[str, Any]) -> str:
    """Keep the full result list, so later pages read it instead of fetching again."""
    search_id = uuid.uuid4().hex
    with store.conn:
        store.conn.execute("DELETE FROM search_pages WHERE created_at < ?", (_fresh_since(store),))
        store.conn.execute(
            "INSERT INTO search_pages (id, created_at, body) VALUES (?, ?, ?)",
            (search_id, now(), json.dumps(body, ensure_ascii=False)),
        )
    return search_id


def _load_page(store: Store, cursor: str) -> tuple[str, int, dict[str, Any]]:
    """The stored results a cursor points into; a cursor that's expired or made up gets the same answer."""
    search_id, _, start = cursor.partition(":")
    row = store.conn.execute(
        "SELECT body FROM search_pages WHERE id = ? AND created_at >= ?", (search_id, _fresh_since(store))
    ).fetchone()
    if row is None or not start.isdecimal():
        raise SettingError(t("search.page_expired", "These results have expired: run the search again."))
    return search_id, int(start), json.loads(row["body"])


def _page(search_id: str, start: int, limit: int, body: dict[str, Any]) -> dict[str, Any]:
    rows = body["jobs"]
    end = start + limit
    return body | {
        "jobs": rows[start:end],
        "total": len(rows),
        "next_cursor": f"{search_id}:{end}" if end < len(rows) else None,
    }


def _notices(store: Store) -> list[str]:
    """What wwft did on its own since the last result, or needs you to know, once."""
    found, notices = pop_notices(store.conn), []
    if merged := found.get("jobs.merged"):
        message = "{count} duplicate jobs merged: names now match without accents"
        notices.append(t("notice.jobs_merged", message, count=merged))
    if merged := found.get("jobs.merged_titles"):
        message = "{count} duplicate jobs merged: job titles now match without gender forms (/a, (m/f))"
        notices.append(t("notice.jobs_merged_titles", message, count=merged))
    if "work_rights.unset" in found and current(store.conn, "work_rights") is None:
        suggested = ",".join(found["work_rights.unset"]).upper()
        unset = "work_rights isn't set, so no remote job is set aside for region. "
        if suggested:
            message = unset + "Your locations suggest {rights}: wwft set work_rights {rights}"
        else:
            message = unset + "Set it, for example: wwft set work_rights {rights}"
        notices.append(t("notice.work_rights_unset", message, rights=suggested or "EU"))
    if "lists.migrated" in found:
        message = "Moved from your old settings into your blacklist: {values}. list_learned has the undo"
        notices.append(t("notice.lists_migrated", message, values=", ".join(found["lists.migrated"])))
    return notices


def _summary(reasons: Counter[Message]) -> dict[str, int]:
    """One line per reason; a reason quoting listings lists each wording with its count."""
    counts, quotes = Counter[str](), defaultdict[str, list[str]](list)
    for reason, count in reasons.items():
        general = reason.general()
        counts[general] += count
        quotes[general] += [f'"{reason.quote}"' + (f" x{count}" if count > 1 else "")] if reason.quote else []
    return {f"{r} ({', '.join(quotes[r])})" if quotes[r] else r: n for r, n in counts.items()}


def _judge(store: Store, filters: SearchFilters, packs: list[MarketPack], queried: set[int]) -> Judge:
    _, places = _wanted_places(filters, packs)
    return Judge(
        filters.model_copy(update={"locations": places}),
        all_families(packs),
        current(store.conn, "work_rights") or [],
        hiring_places(
            (pack.region_names for pack in packs),
            current(store.conn, "remote.region_coverage"),
            (word for pack in packs for word in pack.remote_search_words),
        ),
        jobs.matching_ids(store.conn, filters.query) | queried if filters.query.strip() else None,
        set(current(store.conn, "skills") or []),
        date.today(),
        commute(store.conn, filters.locations, packs),
        {pack.country: pack.implied_languages for pack in packs},
        Rules.load(store.conn, filters),
        {pack.country.lower() for pack in packs},
        Gazetteer(packs),
        current(store.conn, "remote.named_country"),
        current(store.conn, "remote.respect_region_restrictions"),
        local_offset=time.localtime().tm_gmtoff / 3600,
        min_overlap_hours=(
            current(store.conn, "remote.min_overlap_hours")
            if current(store.conn, "remote.timezone_overlap_check")
            else None
        ),
    )


@stage("normalise")
async def _normalise(_: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    loaded = sorted(jobs.load_jobs(ctx.store.conn, ctx.ids), key=jobs.age_day, reverse=True)
    return [Candidate(job) for job in loaded]


stage("employer")(employer_stage)
stage("extract")(extract_stage)
stage("lists")(lists.apply_lists)
stage("verify")(verify.verify_stage)


@stage("filters")
async def _filters(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    for candidate in candidates:
        reasons, flags = ctx.judge.verdict(candidate.job)
        candidate.set_aside.extend(reasons)
        candidate.flags.extend(flags)
        candidate.flags.sort(key=lambda flag: flag.code != _PAYS)  # the stronger flag leads (finding 19)
    return candidates


stage("score")(score_stage)


@stage("present")
async def _present(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    # Candidate.row is what search_jobs or list_filtered returns, and only this stage builds it.
    for c in candidates:
        c.row = ResultRow(**_row(c.job, c.flags, ctx.sources), **c.score)
        if c.set_aside:  # every reason, each with its explanation and quote
            c.row.set_aside = [
                SetAside(
                    code=ReasonCode(m.code.removeprefix("job.")), explanation=m.general(), evidence=m.quote
                )
                for m in c.set_aside
            ]
    return candidates


async def run_search(
    store: Store, requested: SearchFilters, search: str | None
) -> tuple[SearchFilters, dict[str, Any]]:
    """Every result of a new search (of the saved search named, if any), before paging, with the filters as
    applied; the jobs it set aside are kept for list_filtered."""
    packs = _markets_or_ask(store)
    families = all_families(packs)
    _check_families(requested, families)
    prefill_skills(store)
    filters, applied = _apply_preferences(store, requested)
    reports = await _fetch(store, filters, packs, families)
    fetched = {(r["source"], r["scope"]) for r in reports if r["status"] in ("fetched", "partial")}
    stored = {(r["source"], r["scope"]) for r in reports if "served" in r}
    cached = {(r["source"], r["scope"]) for r in reports if r["status"] == "cached"}
    served = [*fetched, *cached, *stored]
    infos = installed_infos()
    by_scope = {key: jobs.current_job_ids(store.conn, *key) for key in served}
    ids = set().union(*by_scope.values())
    not_refetched = set().union(*(by_scope[key] for key in stored)) - set().union(
        *(by_scope[key] for key in fetched)
    )
    searched = {key: infos[key[0]].filters_for(key[1]) for key in served}
    queried = set().union(*(by_scope[key] for key in served if "query" in searched[key]))
    ctx = PipelineContext(store, filters, ids, _judge(store, filters, packs, queried), families, infos)
    candidates = await pipeline.run(ctx)
    for c in candidates:
        if c.row and c.job["id"] in not_refetched:
            c.row.fetched = jobs.short_day(max(item["last_seen_at"] for item in c.job["listings"]))
    rows = [(c.row, c.set_aside) for c in candidates if c.row]
    filtered.record_run(store.conn, search, [row for row, aside in rows if aside])
    kept = [row.output() for row, aside in rows if not aside]
    body = {
        "jobs": kept,
        "set_aside": _summary(set_aside_counts(candidates)),
        "ranking": ctx.ranking,
        "sources": reports,
        "applied_preferences": applied,
        "approximate_filters": sorted({f for report in reports for f in report.get("approximate", [])}),
    }
    return filters, body


def _shares(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Percent of the shown results in each verification category, in the order they're grouped in."""
    counts = Counter(row["verification_category"] for row in rows)
    return {category: round(100 * n / len(rows)) for category, n in counts.items()}


def first_page(store: Store, filters: SearchFilters, body: dict[str, Any]) -> dict[str, Any]:
    body = body | {"verification_share": _shares(body["jobs"])}
    page = _page(_save_page(store, body), 0, filters.limit, body)
    return page | {"changes": unreported_changes(store.conn), "notices": _notices(store)}


async def search_jobs(store: Store, requested: SearchFilters) -> dict[str, Any]:
    with using(layers_for(store.conn, requested.profile)):
        if requested.cursor:
            search_id, start, body = _load_page(store, requested.cursor)
            return _page(search_id, start, requested.limit, body)
        return first_page(store, *await run_search(store, requested, None))


async def scored(store: Store, ids: set[int]) -> list[Candidate]:
    """Stored jobs through the pipeline up to the score, under your preferences and no query."""
    with using(layers_for(store.conn, None)):
        packs = _markets_or_ask(store)
        prefill_skills(store)
        filters, _ = _apply_preferences(store, SearchFilters())
        judge = _judge(store, filters, packs, set())
        ctx = PipelineContext(store, filters, ids, judge, all_families(packs), installed_infos())
        return await pipeline.run(ctx, SCORED)


async def match_job(store: Store, job_id: int) -> dict[str, Any]:
    """One stored job scored under your preferences, with its red flags and why it would be set aside."""
    found = await scored(store, {job_id})
    if not found:
        raise SettingError(t("match.no_job", "no job with id {job_id}", job_id=job_id))
    (candidate,) = found
    return {
        "job_id": job_id,
        "title": candidate.job["title"],
        "company": candidate.job["company"],
        **candidate.score,
        "red_flags": [flag.render() for flag in candidate.flags],
        "set_aside": candidate.set_aside[0].render() if candidate.set_aside else None,
    }
