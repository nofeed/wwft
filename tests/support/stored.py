"""Jobs stored the way a fetch stores them, for tests that need rows without a source call, and the
pipeline context the lane stages run in."""

from datetime import date
from functools import cache
from types import SimpleNamespace

from wwft.budget import record_fetch
from wwft.contracts import SearchFilters
from wwft.db import now
from wwft.jobs import dedupe_key, gender_forms, load_jobs, save_listings
from wwft.packs import installed_packs
from wwft.packs.localities import Gazetteer
from wwft.pipeline import Candidate, PipelineContext
from wwft.settings import Store
from wwft.sources import Job, SourceInfo, installed_infos

SEEN = "2026-12-04T00:00:00+00:00"
FETCHED = now()  # one fetch time, so every job a test saves with store_job is in its source's latest fetch


@cache
def gazetteer() -> Gazetteer:
    return Gazetteer(installed_packs())


def save_job(store: Store, info: SourceInfo, job: Job, seen_at: str = SEEN, scope: str = "it") -> int:
    """Store one listing as a fetch of `scope` would; returns its job id."""
    key = dedupe_key(job, frozenset(), gender_forms([]), gazetteer())
    save_listings(store.conn, info, [(key, job)], scope, seen_at)
    row = store.conn.execute(
        "SELECT job_id FROM job_sources WHERE source = ? AND source_id = ?", (job.source, job.source_id)
    ).fetchone()
    return int(row[0])


def store_job(store, source, scope="it", seen_at=FETCHED, **fields):
    """Save one listing as the latest fetch of (source, scope); returns its job id."""
    job = Job(source=source, source_id=fields.pop("source_id", "1"), **fields)
    job_id = save_job(store, installed_infos()[source], job, seen_at, scope)
    record_fetch(store.conn, source, scope, "ok", seen_at)
    return job_id


def candidates(store, *ids):
    return [
        Candidate(job) for job in sorted(load_jobs(store.conn, set(ids)), key=lambda j: ids.index(j["id"]))
    ]


def context(store, ids, **filters):
    return PipelineContext(
        store, SearchFilters(**filters), set(ids), SimpleNamespace(today=date.today()), [], installed_infos()
    )
