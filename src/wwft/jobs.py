"""The local job store: one row per real job, every source listing that maps to it, and fetch times."""

import json
import re
import sqlite3
from typing import Any

from wwft.claims import normalize
from wwft.companies import normalize_company
from wwft.packs import WorkModePhrases
from wwft.sources import Job

_SPLIT = re.compile(r"[,(/]")


def tag_work_mode(job: Job, phrases: WorkModePhrases) -> Job:
    """Hybrid or remote from explicit wording when the source gave no work mode; the longest phrase wins."""
    if job.remote != "unknown":
        return job
    text = normalize(f"{job.title} {job.description}")
    found = [
        (len(phrase), mode, phrase)
        for mode in ("remote", "hybrid")
        for phrase in getattr(phrases, mode)
        if re.search(rf"(?<!\w){re.escape(normalize(phrase))}(?!\w)", text)
    ]
    if not found:
        return job
    _, mode, phrase = max(found)
    return job.model_copy(update={"remote": mode, "remote_evidence": phrase})


def dedupe_key(job: Job, legal_forms: frozenset[str]) -> str:
    """Exact match on company (legal form ignored), title and city; no company only matches itself."""
    if not job.company:
        return f"{job.source}:{job.source_id}"
    city = _SPLIT.split(job.location or "", maxsplit=1)[0]
    return "|".join((normalize_company(job.company, legal_forms), normalize(job.title), normalize(city)))


def _job_id(conn: sqlite3.Connection, job: Job, key: str, seen_at: str) -> int:
    posted = job.posted_at.isoformat() if job.posted_at else None
    row = conn.execute("SELECT id, posted_at FROM jobs WHERE dedupe_key = ?", (key,)).fetchone()
    if row:
        earliest = min(filter(None, (row["posted_at"], posted)), default=None)
        conn.execute(
            "UPDATE jobs SET last_seen_at = ?, posted_at = ? WHERE id = ?", (seen_at, earliest, row["id"])
        )
        return int(row["id"])
    cursor = conn.execute(
        "INSERT INTO jobs (dedupe_key, title, company, location, country, remote, remote_evidence, "
        "hiring_region, salary_min, salary_max, currency, employment_type, posted_at, description, "
        "first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            key,
            job.title,
            job.company,
            job.location,
            job.country,
            job.remote,
            job.remote_evidence,
            job.hiring_region,
            job.salary_min,
            job.salary_max,
            job.currency,
            job.employment_type,
            posted,
            job.description,
            seen_at,
            seen_at,
        ),
    )
    return int(cursor.lastrowid or 0)


def save_listings(
    conn: sqlite3.Connection, listings: list[Job], scope: str, seen_at: str, legal_forms: frozenset[str]
) -> None:
    with conn:
        for job in listings:
            job_id = _job_id(conn, job, dedupe_key(job, legal_forms), seen_at)
            conn.execute(
                "INSERT INTO job_sources (job_id, source, source_id, scope, url, posted_at, raw, "
                "first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(source, source_id) DO UPDATE SET job_id = excluded.job_id, "
                "scope = excluded.scope, raw = excluded.raw, "
                "last_seen_at = excluded.last_seen_at",
                (
                    job_id,
                    job.source,
                    job.source_id,
                    scope,
                    str(job.url),
                    job.posted_at.isoformat() if job.posted_at else None,
                    json.dumps(job.raw, ensure_ascii=False),
                    seen_at,
                    seen_at,
                ),
            )


def record_fetch(conn: sqlite3.Connection, source: str, scope: str, fetched_at: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO source_fetches (source, scope, fetched_at) VALUES (?, ?, ?) "
            "ON CONFLICT(source, scope) DO UPDATE SET fetched_at = excluded.fetched_at",
            (source, scope, fetched_at),
        )


def last_fetch(conn: sqlite3.Connection, source: str, scope: str) -> str | None:
    row = conn.execute(
        "SELECT fetched_at FROM source_fetches WHERE source = ? AND scope = ?", (source, scope)
    ).fetchone()
    return row["fetched_at"] if row else None


def current_job_ids(conn: sqlite3.Connection, source: str, scope: str) -> set[int]:
    """Jobs the source returned in its latest fetch for this scope."""
    rows = conn.execute(
        "SELECT DISTINCT s.job_id FROM job_sources s JOIN source_fetches f ON f.source = s.source "
        "AND f.scope = s.scope WHERE s.source = ? AND s.scope = ? AND s.last_seen_at >= f.fetched_at",
        (source, scope),
    )
    return {row["job_id"] for row in rows}


def matching_ids(conn: sqlite3.Connection, query: str) -> set[int]:
    words = re.findall(r"\w+", query)
    if not words:
        return set()
    expression = " ".join(f'"{word}"' for word in words)
    return {
        row[0] for row in conn.execute("SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH ?", (expression,))
    }


def load_jobs(conn: sqlite3.Connection, ids: set[int]) -> list[dict[str, Any]]:
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    jobs = {
        row["id"]: dict(row) for row in conn.execute(f"SELECT * FROM jobs WHERE id IN ({marks})", list(ids))
    }
    for job in jobs.values():
        job["listings"] = []
    for row in conn.execute(
        "SELECT job_id, source, url, posted_at, first_seen_at, last_seen_at FROM job_sources "
        f"WHERE job_id IN ({marks}) ORDER BY first_seen_at",
        list(ids),
    ):
        listing = dict(row)
        jobs[listing.pop("job_id")]["listings"].append(listing)
    return list(jobs.values())
