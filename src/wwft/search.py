"""search_jobs: plan which sources run, fetch them in parallel, filter locally, and say what was set aside."""

import asyncio
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
from pydantic import BaseModel, Field

from wwft import __version__, config, embeddings, jobs, rank
from wwft.claims import normalize
from wwft.companies import legal_forms
from wwft.db import now
from wwft.eligibility import eligibility
from wwft.onboarding import prefill_skills
from wwft.packs import (
    Company,
    MarketPack,
    RoleFamily,
    WorkModePhrases,
    all_families,
    family_hits,
    groups_of,
    installed_packs,
    markets_for,
    place_names,
    with_subfamilies,
)
from wwft.resume import latest_resume_text
from wwft.settings import Remote, SettingError, Store, active_packs, current
from wwft.skills import display, required_stack
from wwft.sources import (
    REMOTE_SCOPE,
    SOURCE_ERRORS,
    Installed,
    SearchQuery,
    SourceAdapter,
    SourceInfo,
    discover_sources,
)

SOURCE_TIMEOUT_SECONDS = 10
REMOTE_MARKET_PREFERENCES = ("remote", "any")
ACCEPTED_WORK_MODES = {"remote": {"remote"}, "hybrid": {"hybrid", "remote"}}
COMPANY_BOARDS = "company boards"
FILTER_FIELDS = ("query", "role_families", "locations", "remote", "salary_min", "posted_within_days")
_next_call: dict[str, float] = {}


class SearchFilters(BaseModel):
    query: str = ""
    role_families: list[str] | None = None
    locations: list[str] | None = None
    remote: Remote | None = None
    salary_min: int | None = Field(default=None, gt=0)
    currency: str = "EUR"
    posted_within_days: int | None = Field(default=None, ge=1)
    sources: list[str] | None = None
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = None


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


def _companies(store: Store) -> list[Company]:
    seeded = [company for pack in active_packs(store.conn) for company in pack.companies]
    known = {(company.ats, company.slug) for company in seeded}
    own = [ref.split(":", 1) for ref in current(store.conn, "companies")]
    return seeded + [Company(name=slug, ats=ats, slug=slug) for ats, slug in own if (ats, slug) not in known]


def _switches(store: Store) -> Switches:
    return Switches(
        markets={pack.country.lower() for pack in active_packs(store.conn)},
        remote_market=current(store.conn, "remote") in REMOTE_MARKET_PREFERENCES,
        enabled=set(current(store.conn, "enabled_sources")),
        disabled=set(current(store.conn, "disabled_sources")),
        companies=_companies(store),
    )


def _source_off(name: str, found: Installed, switches: Switches, missing: list[str]) -> str | None:
    if name in switches.disabled:
        return "off: in disabled_sources"
    if found.origin == "third-party" and name not in switches.enabled:
        return "off: third-party, add it to enabled_sources to switch it on"
    if missing:
        return f"needs key: {', '.join(f'sources.{name}.{field}' for field in missing)}"
    return None


def _scope_state(name: str, info: SourceInfo, scope: str, switches: Switches) -> str:
    if f"{name}:{scope}" in switches.disabled:
        return f"off for {scope}: in disabled_sources"
    if scope == REMOTE_SCOPE:
        return "active" if switches.remote_market else "remote market is off: set remote to remote or any"
    return "active" if scope in switches.markets else "not in your markets"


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
        "needs_key": bool(info.key_fields),
    }


def plan(store: Store) -> tuple[list[Task], dict[str, list[dict[str, Any]]]]:
    """The fetches to run, and every source by country (or remote, or company boards): active or why not."""
    switches = _switches(store)
    tasks: list[Task] = []
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for name, found in sorted(discover_sources().items()):
        info = found.adapter.info
        missing = [field for field in info.key_fields if not config.get_key(store.paths, name, field)]
        off = _source_off(name, found, switches, missing)
        for scope in [*info.countries, *([REMOTE_SCOPE] if info.remote else [])]:
            state = off or _scope_state(name, info, scope, switches)
            groups[scope].append(_source_row(name, found, state))
            tasks += [Task(found.adapter, scope)] if state == "active" else []
        if info.ats:
            boards = [company for company in switches.companies if company.ats == info.ats]
            state = off or ("active" if boards else f"no {info.ats} companies configured")
            groups[COMPANY_BOARDS].append(
                _source_row(name, found, state) | {"companies": [c.slug for c in boards]}
            )
            tasks += [Task(found.adapter, c.slug, c) for c in boards] if state == "active" else []
    return tasks, dict(groups)


def _is_fresh(info: SourceInfo, fetched_at: str | None) -> bool:
    if info.feed_interval is None or fetched_at is None:
        return False
    return datetime.now(UTC) - datetime.fromisoformat(fetched_at) < info.feed_interval


def _wait_for(name: str, per_minute: float) -> float:
    """Seconds until this source's next call is allowed, reserving that slot."""
    now_s = time.monotonic()
    start = max(now_s, _next_call.get(name, now_s))
    _next_call[name] = start + 60 / per_minute
    return start - now_s


@dataclass(frozen=True)
class Context:
    store: Store
    client: httpx.AsyncClient
    query: SearchQuery
    phrases: WorkModePhrases
    legal_forms: frozenset[str]
    rate_limits: dict[str, float]
    active_filters: frozenset[str]


async def _run(task: Task, ctx: Context) -> dict[str, Any]:
    info = task.adapter.info
    report: dict[str, Any] = {"source": info.id, "scope": task.scope}
    approximate = sorted(ctx.active_filters - info.filters_for(task.scope))
    if _is_fresh(info, jobs.last_fetch(ctx.store.conn, info.id, task.scope)):
        return report | {"status": "cached", "approximate": approximate}
    keys = {field: config.get_key(ctx.store.paths, info.id, field) or "" for field in info.key_fields}
    # The rate-limit wait is not the source's time: the timeout starts after it.
    await asyncio.sleep(_wait_for(info.id, ctx.rate_limits.get(info.id, info.rate_limit_per_minute)))
    started = now()
    try:
        async with asyncio.timeout(SOURCE_TIMEOUT_SECONDS):
            scoped = ctx.query.model_copy(update={"country": task.scope, "company": task.company})
            adapter = task.adapter(keys, ctx.client)
            listings = [
                jobs.tag_work_mode(adapter.normalise(raw, scoped), ctx.phrases)
                for raw in await adapter.search(scoped)
            ]
    except SOURCE_ERRORS as exc:
        # The type, never the message: an HTTP error message carries the request URL and its API key.
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        return report | {"status": "failed", "error": type(exc).__name__ + (f" {status}" if status else "")}
    jobs.save_listings(ctx.store.conn, listings, task.scope, started, ctx.legal_forms)
    jobs.record_fetch(ctx.store.conn, info.id, task.scope, started)
    return report | {"status": "fetched", "count": len(listings), "approximate": approximate}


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


@dataclass
class Judge:
    filters: SearchFilters
    families: list[Any]
    countries: set[str]
    query_ids: set[int] | None
    remote_ids: set[int]
    skills: set[str]

    def verdict(self, job: dict[str, Any]) -> tuple[str | None, list[str]]:
        """(reason it is set aside, or None) and the flags it is shown with."""
        flags: list[str] = []
        checks = (
            self._eligible,
            self._query,
            self._family,
            self._stack,
            self._work_mode,
            self._location,
            self._salary,
            self._age,
        )
        for check in checks:
            reason = check(job, flags)
            if reason:
                return reason, flags
        return None, flags

    def _eligible(self, job: dict[str, Any], flags: list[str]) -> str | None:
        if job["id"] not in self.remote_ids or job["remote"] != "remote":
            return None
        label = eligibility(job["hiring_region"], self.countries)
        if label == "unclear":
            flags.append("hiring region not stated")
        return "hiring region excludes your markets" if label == "not_eligible" else None

    def _query(self, job: dict[str, Any], flags: list[str]) -> str | None:
        return (
            "does not match the query"
            if self.query_ids is not None and job["id"] not in self.query_ids
            else None
        )

    def _family(self, job: dict[str, Any], flags: list[str]) -> str | None:
        if not self.filters.role_families:
            return None
        hits = {family_id for _, family_id, _ in family_hits(job["title"], self.families)}
        wanted = with_subfamilies(self.filters.role_families, self.families)
        if hits & wanted:
            return None
        if not hits or hits & groups_of(wanted, self.families):
            flags.append("role family unclear")
            return None
        return "other role family"

    def _stack(self, job: dict[str, Any], flags: list[str]) -> str | None:
        needed = required_stack(job["title"], job["description"]) if self.skills else set()
        if not needed or needed & self.skills:
            return None
        return f"needs {' or '.join(sorted(display(s) for s in needed))}, not on your resume"

    def _work_mode(self, job: dict[str, Any], flags: list[str]) -> str | None:
        accepted = ACCEPTED_WORK_MODES.get(self.filters.remote or "any")
        if accepted is None:
            return None
        if job["remote"] == "unknown":
            flags.append("work mode not stated")
            return None
        return None if job["remote"] in accepted else f"not {' or '.join(sorted(accepted))}"

    def _location(self, job: dict[str, Any], flags: list[str]) -> str | None:
        if not self.filters.locations or job["remote"] == "remote":
            return None
        if not job["location"]:
            flags.append("location not stated")
            return None
        where = normalize(job["location"])
        return (
            None
            if any(normalize(place) in where for place in self.filters.locations)
            else "outside your locations"
        )

    def _salary(self, job: dict[str, Any], flags: list[str]) -> str | None:
        top = job["salary_max"] or job["salary_min"]
        if self.filters.salary_min is None or top is None or job["currency"] != self.filters.currency:
            return None
        return "below your salary floor" if top < self.filters.salary_min else None

    def _age(self, job: dict[str, Any], flags: list[str]) -> str | None:
        days = self.filters.posted_within_days
        if days is None or not job["posted_at"]:
            return None
        cutoff = date.today() - timedelta(days=days)
        return f"posted more than {days} days ago" if date.fromisoformat(job["posted_at"]) < cutoff else None


def _row(job: dict[str, Any], flags: list[str], names: dict[str, str]) -> dict[str, Any]:
    salary = None
    if job["salary_min"] or job["salary_max"]:
        salary = f"{job['salary_min'] or '?'}-{job['salary_max'] or '?'} {job['currency'] or ''}".strip()
    return {
        "id": job["id"],
        "title": job["title"],
        "company": job["company"],
        "location": job["location"],
        "remote": job["remote"],
        "salary": salary,
        "posted_at": job["posted_at"],
        "sources": [
            {"name": names.get(item["source"], item["source"]), "url": item["url"]}
            for item in job["listings"]
        ],
        "flags": flags,
    }


def _keywords(store: Store, filters: SearchFilters) -> list[str]:
    families = {family.id: family for family in all_families(active_packs(store.conn))}
    chosen = [families[family_id] for family_id in filters.role_families or [] if family_id in families]
    return [word for family in chosen for word in family.keywords]


def _semantic(
    store: Store, kept: list[dict[str, Any]], wanted: list[RoleFamily]
) -> tuple[dict[int, float], dict[str, str]]:
    """Closeness to your resume and, by title, to your own role families; each scaled within these results.

    Titles alone place a job in a family far better than title plus description, where the opening
    boilerplate drowns the role (tested on 213 real titles: 12 of 14 labelled ones right versus 1).
    """
    name = current(store.conn, "embedding_model")
    text = latest_resume_text(store)
    if name == embeddings.OFF or not text or not kept:
        return {}, {"model": name, "semantic": "off" if name == embeddings.OFF else "no resume or no jobs"}
    try:
        resume = embeddings.resume_vector(name, store.paths.cache_dir, text)
        vectors = embeddings.job_vectors(store.conn, name, store.paths.cache_dir, kept)
        family_fit = _family_fit(store, name, kept, wanted)
    except embeddings.MODEL_ERRORS as exc:
        return {}, {"model": name, "semantic": f"unavailable ({type(exc).__name__}): skills and date only"}
    resume_fit = rank.scaled({job_id: float(vector @ resume) for job_id, vector in vectors.items()})
    if not family_fit:
        return resume_fit, {"model": name, "semantic": "on"}
    return {job_id: (fit + family_fit[job_id]) / 2 for job_id, fit in resume_fit.items()}, {
        "model": name,
        "semantic": "on, with role-family fit",
    }


def _family_fit(
    store: Store, name: str, kept: list[dict[str, Any]], wanted: list[RoleFamily]
) -> dict[int, float]:
    if not wanted:
        return {}
    family_vectors = embeddings.encode(
        name, store.paths.cache_dir, [embeddings.family_text(f, name) for f in wanted]
    )
    _, passage = embeddings.PREFIXES.get(name, ("", ""))
    titles = embeddings.encode(name, store.paths.cache_dir, [passage + job["title"] for job in kept])
    closest = (titles @ family_vectors.T).max(axis=1)
    return rank.scaled({job["id"]: float(fit) for job, fit in zip(kept, closest, strict=True)})


def _markets_or_ask(store: Store) -> list[MarketPack]:
    packs = active_packs(store.conn)
    if packs:
        return packs
    suggested = markets_for(current(store.conn, "locations") or [], installed_packs())
    hint = f" Your locations suggest: {', '.join(suggested)}." if suggested else ""
    raise SettingError(f"Which countries should wwft search? Set markets (e.g. it).{hint}")


def _active_filters(filters: SearchFilters) -> frozenset[str]:
    return frozenset(f for f in FILTER_FIELDS if getattr(filters, f) not in (None, "", [], "any"))


def _phrases(store: Store, packs: list[MarketPack]) -> WorkModePhrases:
    own = current(store.conn, "work_mode_phrases")
    if own is not None:
        return WorkModePhrases.model_validate(own)
    return WorkModePhrases(
        remote=[phrase for pack in packs for phrase in pack.work_mode_phrases.remote],
        hybrid=[phrase for pack in packs for phrase in pack.work_mode_phrases.hybrid],
    )


async def _fetch(store: Store, filters: SearchFilters, packs: list[MarketPack]) -> list[dict[str, Any]]:
    tasks, _ = plan(store)
    if filters.sources is not None:
        tasks = [task for task in tasks if task.adapter.info.id in filters.sources]
    query = SearchQuery(
        query=filters.query, keywords=_keywords(store, filters), posted_within_days=filters.posted_within_days
    )
    headers = {"User-Agent": f"wwft/{__version__}"}
    async with httpx.AsyncClient(
        timeout=SOURCE_TIMEOUT_SECONDS, headers=headers, follow_redirects=True
    ) as client:
        ctx = Context(
            store,
            client,
            query,
            _phrases(store, packs),
            legal_forms(packs),
            current(store.conn, "rate_limits"),
            _active_filters(filters),
        )
        return list(await asyncio.gather(*(_run(task, ctx) for task in tasks)))


async def search_jobs(store: Store, requested: SearchFilters) -> dict[str, Any]:
    packs = _markets_or_ask(store)
    prefill_skills(store)
    filters, applied = _apply_preferences(store, requested)
    reports = await _fetch(store, filters, packs)
    served = [(r["source"], r["scope"]) for r in reports if r["status"] != "failed"]
    ids = {job_id for source, scope in served for job_id in jobs.current_job_ids(store.conn, source, scope)}
    remote_ids = {
        i for s, scope in served if scope == REMOTE_SCOPE for i in jobs.current_job_ids(store.conn, s, scope)
    }
    families = all_families(packs)
    candidates = sorted(jobs.load_jobs(store.conn, ids), key=lambda j: j["posted_at"] or "", reverse=True)
    places = [name for where in filters.locations or [] for name in place_names(where, packs)]
    judge = Judge(
        filters.model_copy(update={"locations": places or filters.locations}),
        families,
        {pack.country.lower() for pack in packs},
        jobs.matching_ids(store.conn, filters.query) if filters.query.strip() else None,
        remote_ids,
        set(current(store.conn, "skills") or []),
    )
    names = {name: found.adapter.info.name for name, found in discover_sources().items()}
    passed, set_aside = [], Counter[str]()
    for job in candidates:
        reason, flags = judge.verdict(job)
        if reason:
            set_aside[reason] += 1
        else:
            passed.append((job, flags))
    wanted_ids = with_subfamilies(filters.role_families or [], families)
    wanted = [family for family in families if family.id in wanted_ids]
    semantic, ranking = _semantic(store, [job for job, _ in passed], wanted)
    today = date.today()
    kept = [
        _row(job, flags, names) | rank.score(job, judge.skills, semantic.get(job["id"], rank.NEUTRAL), today)
        for job, flags in passed
    ]
    kept.sort(key=lambda row: row["score"], reverse=True)  # stable: newest first among equal scores
    start = int(filters.cursor or 0)
    page = kept[start : start + filters.limit]
    approximate = sorted({f for report in reports for f in report.get("approximate", [])})
    return {
        "jobs": page,
        "total": len(kept),
        "next_cursor": str(start + filters.limit) if start + filters.limit < len(kept) else None,
        "set_aside": dict(set_aside),
        "ranking": ranking,
        "sources": list(reports),
        "applied_preferences": applied,
        "approximate_filters": approximate,
    }
