"""Jobs stored the way a fetch stores them, for tests that need rows without a source call."""

from wwft.jobs import dedupe_key, gender_forms, save_listings
from wwft.settings import Store
from wwft.sources import Job, SourceInfo

SEEN = "2026-12-04T00:00:00+00:00"


def save_job(store: Store, info: SourceInfo, job: Job, seen_at: str = SEEN) -> int:
    """Store one listing as a fetch of scope "it" would; returns its job id."""
    save_listings(store.conn, info, [(dedupe_key(job, frozenset(), gender_forms([])), job)], "it", seen_at)
    row = store.conn.execute(
        "SELECT job_id FROM job_sources WHERE source = ? AND source_id = ?", (job.source, job.source_id)
    ).fetchone()
    return int(row[0])
