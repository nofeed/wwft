"""Dedupe keys with accents and apostrophes folded; jobs that now share a key merge into the oldest.

Idempotent: a folded key folds to itself, and a merged job is gone.
"""

import sqlite3

from wwft.claims import normalize
from wwft.db import set_notice
from wwft.jobs import refresh_job


def _absorb(conn: sqlite3.Connection, kept: int, other: int) -> None:
    """Move a duplicate's listings to the job kept, and drop the duplicate."""
    conn.execute("UPDATE job_sources SET job_id = ? WHERE job_id = ?", (kept, other))
    conn.execute(
        "UPDATE jobs SET "
        "posted_at = min(coalesce(jobs.posted_at, o.posted_at), coalesce(o.posted_at, jobs.posted_at)), "
        "first_seen_at = min(jobs.first_seen_at, o.first_seen_at), "
        "last_seen_at = max(jobs.last_seen_at, o.last_seen_at), "
        "description = coalesce(nullif(jobs.description, ''), o.description) "
        "FROM (SELECT * FROM jobs WHERE id = ?) AS o WHERE jobs.id = ?",
        (other, kept),
    )
    conn.execute("DELETE FROM job_vectors WHERE job_id = ?", (other,))
    conn.execute(
        "INSERT INTO jobs_fts (jobs_fts, rowid, title, company, description) "
        "SELECT 'delete', id, title, company, description FROM jobs WHERE id = ?",
        (other,),
    )
    conn.execute("DELETE FROM jobs WHERE id = ?", (other,))


def migrate(conn: sqlite3.Connection) -> None:
    groups: dict[str, list[int]] = {}
    for row in conn.execute("SELECT id, dedupe_key, company FROM jobs ORDER BY first_seen_at, id"):
        key = normalize(row["dedupe_key"]) if row["company"] else row["dedupe_key"]
        groups.setdefault(key, []).append(row["id"])
    merged = 0
    for key, (kept, *others) in groups.items():
        for other in others:
            _absorb(conn, kept, other)
        conn.execute("UPDATE jobs SET dedupe_key = ? WHERE id = ?", (key, kept))
        if others:
            refresh_job(conn, kept)
        merged += len(others)
    if merged:
        set_notice(conn, "jobs.merged", merged)
