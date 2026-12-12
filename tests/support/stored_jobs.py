"""Jobs saved as one source's latest fetch, and the pipeline context the lane stages run in."""

from datetime import date
from types import SimpleNamespace

from wwft.budget import record_fetch
from wwft.contracts import SearchFilters
from wwft.db import now
from wwft.jobs import dedupe_key, load_jobs, save_listings
from wwft.pipeline import Candidate, PipelineContext
from wwft.sources import Job, installed_infos

SEEN = now()  # one fetch time, so every job a test saves is in its source's latest fetch


def store_job(store, source, scope="it", seen_at=SEEN, **fields):
    """Save one listing as the latest fetch of (source, scope); returns its job id."""
    job = Job(source=source, source_id=fields.pop("source_id", "1"), **fields)
    key = dedupe_key(job, frozenset())
    save_listings(store.conn, installed_infos()[source], [(key, job)], scope, seen_at)
    record_fetch(store.conn, source, scope, "ok", seen_at)
    return store.conn.execute(
        "SELECT job_id FROM job_sources WHERE source = ? AND source_id = ?", (source, job.source_id)
    ).fetchone()[0]


def candidates(store, *ids):
    return [
        Candidate(job) for job in sorted(load_jobs(store.conn, set(ids)), key=lambda j: ids.index(j["id"]))
    ]


def context(store, ids, **filters):
    return PipelineContext(
        store, SearchFilters(**filters), set(ids), SimpleNamespace(today=date.today()), [], installed_infos()
    )
