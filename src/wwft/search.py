"""search_jobs: plan which sources run, fetch them in parallel, filter locally, and say what was set aside."""

import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import numpy as np
from pydantic import BaseModel, Field

from wwft import __version__, config, embeddings, jobs, rank
from wwft.claims import normalize
from wwft.db import now
from wwft.eligibility import eligibility
from wwft.onboarding import prefill_skills
from wwft.packs import Company, RoleFamily, all_families, family_hits
from wwft.resume import latest_resume_text
from wwft.settings import Remote, Store, active_packs, current
from wwft.skills import display, required_stack
from wwft.sources import REMOTE_SCOPE, SOURCE_ERRORS, SearchQuery, SourceAdapter, discover_sources

SOURCE_TIMEOUT_SECONDS = 10
FAMILY_MIN_CLOSENESS = 0.5
FAMILY_MIN_LEAD = 0.05
REMOTE_MARKET_PREFERENCES = ("remote", "any")
ACCEPTED_WORK_MODES = {"remote": {"remote"}, "hybrid": {"hybrid", "remote"}}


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


def _companies(store: Store) -> list[Company]:
    seeded = [company for pack in active_packs(store.conn) for company in pack.companies]
    known = {(company.ats, company.slug) for company in seeded}
    own = [ref.split(":", 1) for ref in current(store.conn, "companies")]
    return seeded + [Company(name=slug, ats=ats, slug=slug) for ats, slug in own if (ats, slug) not in known]


def _tasks_for(adapter: type[SourceAdapter], store: Store, countries: set[str]) -> tuple[list[Task], str]:
    tasks = [Task(adapter, country) for country in sorted(countries & set(adapter.countries))]
    remote_market = current(store.conn, "remote") in REMOTE_MARKET_PREFERENCES
    if adapter.remote and remote_market:
        tasks.append(Task(adapter, REMOTE_SCOPE))
    if adapter.ats:
        tasks += [Task(adapter, c.slug, c) for c in _companies(store) if c.ats == adapter.ats]
    if tasks:
        return tasks, "active"
    if adapter.remote and not adapter.countries and not remote_market:
        return [], "remote market is off: set remote to remote or any"
    return [], "covers none of your markets" if not adapter.ats else f"no {adapter.ats} companies configured"


def plan(store: Store) -> tuple[list[Task], list[dict[str, Any]]]:
    """The fetches to run, and one status line per source, active or not and why."""
    countries = {pack.country.lower() for pack in active_packs(store.conn)}
    disabled = set(current(store.conn, "disabled_sources"))
    tasks: list[Task] = []
    statuses = []
    for name, adapter in sorted(discover_sources().items()):
        missing = [field for field in adapter.key_fields if not config.get_key(store.paths, name, field)]
        found: list[Task] = []
        if name in disabled:
            state = "switched off (disabled_sources)"
        elif missing:
            state = f"needs key: {', '.join(f'sources.{name}.{field}' for field in missing)}"
        else:
            found, state = _tasks_for(adapter, store, countries)
        tasks += found
        statuses.append(
            {
                "source": name,
                "name": adapter.display_name,
                "status": state,
                "scopes": [task.scope for task in found],
                "terms_url": adapter.terms_url,
            }
        )
    return tasks, statuses


def _is_fresh(adapter: type[SourceAdapter], fetched_at: str | None) -> bool:
    if adapter.feed_interval is None or fetched_at is None:
        return False
    return datetime.now(UTC) - datetime.fromisoformat(fetched_at) < adapter.feed_interval


async def _run(task: Task, store: Store, client: httpx.AsyncClient, query: SearchQuery) -> dict[str, Any]:
    name = task.adapter.name
    report: dict[str, Any] = {"source": name, "scope": task.scope}
    if _is_fresh(task.adapter, jobs.last_fetch(store.conn, name, task.scope)):
        return report | {"status": "cached"}
    keys = {field: config.get_key(store.paths, name, field) or "" for field in task.adapter.key_fields}
    started = now()
    try:
        async with asyncio.timeout(SOURCE_TIMEOUT_SECONDS):
            scoped = query.model_copy(update={"country": task.scope, "company": task.company})
            listings = await task.adapter(keys, client).search(scoped)
    except SOURCE_ERRORS as exc:
        # The type, never the message: an HTTP error message carries the request URL and its API key.
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        return report | {"status": "failed", "error": type(exc).__name__ + (f" {status}" if status else "")}
    jobs.save_listings(store.conn, listings, task.scope, started)
    jobs.record_fetch(store.conn, name, task.scope, started)
    return report | {"status": "fetched", "count": len(listings)}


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
    family_guesses: dict[int, str]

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
        if not hits and job["id"] in self.family_guesses:
            wanted = self.family_guesses[job["id"]] in self.filters.role_families
            return None if wanted else "other role family (from its description)"
        if not hits:
            flags.append("role family unclear")
            return None
        return None if hits & set(self.filters.role_families) else "other role family"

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


def family_guesses(
    store: Store, candidates: list[dict[str, Any]], families: list[RoleFamily]
) -> dict[int, str]:
    """For jobs whose title names no family synonym: the family their text is clearly closest to.

    "Clearly" means close enough and well ahead of the runner-up; the rest stay "role family unclear".
    """
    name = current(store.conn, "embedding_model")
    unclear = [job for job in candidates if not family_hits(job["title"], families)]
    if name == embeddings.OFF or not unclear or len(families) < 2:
        return {}
    try:
        family_vectors = embeddings.encode(
            name, store.paths.cache_dir, [embeddings.family_text(family, name) for family in families]
        )
        vectors = embeddings.job_vectors(store.conn, name, store.paths.cache_dir, unclear)
    except embeddings.MODEL_ERRORS:
        return {}
    guesses = {}
    for job_id, vector in vectors.items():
        closeness = family_vectors @ vector
        second, best = np.sort(closeness)[-2:]
        if best >= FAMILY_MIN_CLOSENESS and best - second >= FAMILY_MIN_LEAD:
            guesses[job_id] = families[int(np.argmax(closeness))].id
    return guesses


def _semantic(store: Store, kept: list[dict[str, Any]]) -> tuple[dict[int, float], dict[str, str]]:
    """Resume-to-job closeness scaled within these results, and how ranking was done."""
    name = current(store.conn, "embedding_model")
    text = latest_resume_text(store)
    if name == embeddings.OFF or not text or not kept:
        return {}, {"model": name, "semantic": "off" if name == embeddings.OFF else "no resume or no jobs"}
    try:
        resume = embeddings.resume_vector(name, store.paths.cache_dir, text)
        vectors = embeddings.job_vectors(store.conn, name, store.paths.cache_dir, kept)
    except embeddings.MODEL_ERRORS as exc:
        return {}, {
            "model": name,
            "semantic": f"unavailable ({type(exc).__name__}): skills and date only",
        }
    closeness = {job_id: float(vector @ resume) for job_id, vector in vectors.items()}
    return rank.scaled(closeness), {"model": name, "semantic": "on"}


async def search_jobs(store: Store, requested: SearchFilters) -> dict[str, Any]:
    prefill_skills(store)
    filters, applied = _apply_preferences(store, requested)
    tasks, _ = plan(store)
    if filters.sources is not None:
        tasks = [task for task in tasks if task.adapter.name in filters.sources]
    query = SearchQuery(
        query=filters.query, keywords=_keywords(store, filters), posted_within_days=filters.posted_within_days
    )
    headers = {"User-Agent": f"wwft/{__version__}"}
    async with httpx.AsyncClient(
        timeout=SOURCE_TIMEOUT_SECONDS, headers=headers, follow_redirects=True
    ) as client:
        reports = await asyncio.gather(*(_run(task, store, client, query) for task in tasks))
    served = [(r["source"], r["scope"]) for r in reports if r["status"] != "failed"]
    ids = {job_id for source, scope in served for job_id in jobs.current_job_ids(store.conn, source, scope)}
    remote_ids = {
        i for s, scope in served if scope == REMOTE_SCOPE for i in jobs.current_job_ids(store.conn, s, scope)
    }
    packs = active_packs(store.conn)
    families = all_families(packs)
    candidates = sorted(jobs.load_jobs(store.conn, ids), key=lambda j: j["posted_at"] or "", reverse=True)
    judge = Judge(
        filters,
        families,
        {pack.country.lower() for pack in packs},
        jobs.matching_ids(store.conn, filters.query) if filters.query.strip() else None,
        remote_ids,
        set(current(store.conn, "skills") or []),
        family_guesses(store, candidates, families) if filters.role_families else {},
    )
    names = {name: adapter.display_name for name, adapter in discover_sources().items()}
    passed, set_aside = [], Counter[str]()
    for job in candidates:
        reason, flags = judge.verdict(job)
        if reason:
            set_aside[reason] += 1
        else:
            passed.append((job, flags))
    semantic, ranking = _semantic(store, [job for job, _ in passed])
    today = date.today()
    kept = [
        _row(job, flags, names) | rank.score(job, judge.skills, semantic.get(job["id"], rank.NEUTRAL), today)
        for job, flags in passed
    ]
    kept.sort(key=lambda row: row["score"], reverse=True)  # stable: newest first among equal scores
    start = int(filters.cursor or 0)
    page = kept[start : start + filters.limit]
    approximate = [f for f in ("query", "role_families", "locations") if getattr(filters, f)]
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
