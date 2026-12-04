"""The local job store: one row per real job, every source listing that maps to it, and fetch times."""

import json
import re
import sqlite3
from typing import Any

from wwft.claims import normalize
from wwft.companies import normalize_company
from wwft.db import inserted_id
from wwft.packs import WorkModePhrases
from wwft.sources import Job, SourceInfo, WorkMode

_SPLIT = re.compile(r"[,(/]")
# Fields a later listing of the same job may fill in, or disagree on.
MERGED = ("location", "country", "remote", "hiring_region", "salary_min", "salary_max", "currency")
EMPTY = (None, "", "unknown")


def phrase_work_mode(text: str, phrases: WorkModePhrases) -> tuple[WorkMode, list[str]]:
    """The work mode explicit wording states, and every phrase matched.

    Hybrid wins over remote ("ibrida: 2 giorni da remoto"), unless the hybrid words sit inside a remote
    phrase ("full smart working" is remote).
    """
    haystack = normalize(text)
    found = {
        mode: [
            (match.start(), match.end(), phrase)
            for phrase in getattr(phrases, mode)
            for match in re.finditer(rf"(?<!\w){re.escape(normalize(phrase))}(?!\w)", haystack)
        ]
        for mode in ("remote", "hybrid")
    }
    hybrid = [h for h in found["hybrid"] if not any(r[0] <= h[0] and h[1] <= r[1] for r in found["remote"])]
    evidence = list(dict.fromkeys(phrase for _, _, phrase in sorted(found["remote"] + found["hybrid"])))
    mode: WorkMode = "hybrid" if hybrid else "remote" if found["remote"] else "unknown"
    return mode, evidence if mode != "unknown" else []


def tag_work_mode(job: Job, phrases: WorkModePhrases) -> Job:
    """Hybrid or remote from explicit wording when the source gave no work mode."""
    if job.remote != "unknown":
        return job
    mode, evidence = phrase_work_mode(f"{job.title} {job.description}", phrases)
    return job.model_copy(update={"remote": mode, "remote_evidence": evidence or None})


def retag(conn: sqlite3.Connection, phrases: WorkModePhrases) -> dict[str, int]:
    """Re-tag every stored job whose work mode came from wording (or is unknown); how many now are what.

    Runs inside the caller's transaction.
    """
    changed: dict[str, int] = {}
    rows = conn.execute(
        "SELECT id, title, description, remote, remote_evidence FROM jobs "
        "WHERE remote_evidence IS NOT NULL OR remote = 'unknown'"
    ).fetchall()
    for row in rows:
        mode, evidence = phrase_work_mode(f"{row['title']} {row['description']}", phrases)
        stored = json.dumps(evidence) if evidence else None
        if (mode, stored) == (row["remote"], row["remote_evidence"]):
            continue
        conn.execute(
            "UPDATE jobs SET remote = ?, remote_evidence = ? WHERE id = ?", (mode, stored, row["id"])
        )
        if mode != row["remote"]:
            changed[mode] = changed.get(mode, 0) + 1
    return changed


def dedupe_key(job: Job, legal_forms: frozenset[str]) -> str:
    """Exact match on company (legal form ignored), title and city; no company only matches itself."""
    if not job.company:
        return f"{job.source}:{job.source_id}"
    city = _SPLIT.split(job.location or "", maxsplit=1)[0]
    return "|".join((normalize_company(job.company, legal_forms), normalize(job.title), normalize(city)))


def _fields(job: Job) -> dict[str, Any]:
    return {name: getattr(job, name) for name in MERGED}


def _stated_elsewhere(conn: sqlite3.Connection, job_id: int, source: str, name: str, value: Any) -> bool:
    """Whether a listing from another source states this value: then it isn't this source's to replace."""
    rows = conn.execute(
        "SELECT fields FROM job_sources WHERE job_id = ? AND source != ? AND fields IS NOT NULL",
        (job_id, source),
    )
    return any(json.loads(row["fields"]).get(name) == value for row in rows)


def _merge(conn: sqlite3.Connection, row: sqlite3.Row, job: Job, info: SourceInfo) -> dict[str, Any]:
    """Fill what the stored job lacks; the employer's own board (an ATS) overrides aggregators.

    A value only wording suggested gives way to a stated one. A real conflict keeps the stored value and
    names the field in `disagree`; every listing keeps its own values for get_job.
    """
    update: dict[str, Any] = {}
    disagree = set(json.loads(row["disagree"] or "[]"))
    inferred = row["remote_evidence"] is not None
    for name, new in _fields(job).items():
        old = row[name]
        if new in EMPTY or new == old:
            continue
        if name == "remote" and job.remote_evidence and not inferred and old not in EMPTY:
            continue
        replace = (
            info.ats is not None
            or old in EMPTY
            or (name == "remote" and inferred)
            or not _stated_elsewhere(conn, row["id"], job.source, name, old)
        )
        if replace:
            update[name] = new
        else:
            disagree.add(name)
    if "remote" in update:
        update["remote_evidence"] = json.dumps(job.remote_evidence) if job.remote_evidence else None
    if not row["description"] and job.description:
        update["description"] = job.description
    update["disagree"] = json.dumps(sorted(disagree)) if disagree else None
    return update


def _job_id(conn: sqlite3.Connection, job: Job, info: SourceInfo, key: str, seen_at: str) -> int:
    posted = job.posted_at.isoformat() if job.posted_at else None
    row = conn.execute("SELECT * FROM jobs WHERE dedupe_key = ?", (key,)).fetchone()
    if row:
        earliest = min(filter(None, (row["posted_at"], posted)), default=None)
        update = _merge(conn, row, job, info) | {"last_seen_at": seen_at, "posted_at": earliest}
        assignments = ", ".join(f"{name} = ?" for name in update)
        conn.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", (*update.values(), row["id"]))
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
            json.dumps(job.remote_evidence) if job.remote_evidence else None,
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
    return inserted_id(cursor)


def save_listings(
    conn: sqlite3.Connection, info: SourceInfo, keyed: list[tuple[str, Job]], scope: str, seen_at: str
) -> None:
    """Store one fetch: each listing under its dedupe key (see dedupe_key)."""
    with conn:
        for key, job in keyed:
            job_id = _job_id(conn, job, info, key, seen_at)
            conn.execute(
                "INSERT INTO job_sources (job_id, source, source_id, scope, url, posted_at, raw, fields, "
                "first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(source, source_id) DO UPDATE SET job_id = excluded.job_id, "
                "scope = excluded.scope, raw = excluded.raw, fields = excluded.fields, "
                "last_seen_at = excluded.last_seen_at",
                (
                    job_id,
                    job.source,
                    job.source_id,
                    scope,
                    str(job.url),
                    job.posted_at.isoformat() if job.posted_at else None,
                    json.dumps(job.raw, ensure_ascii=False),
                    json.dumps(_fields(job), ensure_ascii=False),
                    seen_at,
                    seen_at,
                ),
            )


def current_job_ids(conn: sqlite3.Connection, source: str, scope: str) -> set[int]:
    """Jobs the source returned in its latest fetch for this scope."""
    rows = conn.execute(
        "SELECT DISTINCT job_id FROM job_sources WHERE source = ? AND scope = ? AND last_seen_at >= "
        "(SELECT max(at) FROM source_fetches WHERE source = ? AND scope = ? AND kind = 'fetch' "
        "AND status IN ('ok', 'partial'))",
        (source, scope, source, scope),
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
        job["remote_evidence"] = json.loads(job["remote_evidence"] or "[]")
        job["disagree"] = json.loads(job["disagree"] or "[]")
    for row in conn.execute(
        "SELECT job_id, source, url, posted_at, fields, first_seen_at, last_seen_at FROM job_sources "
        f"WHERE job_id IN ({marks}) ORDER BY first_seen_at",
        list(ids),
    ):
        listing = dict(row)
        listing["fields"] = json.loads(listing["fields"] or "{}")
        jobs[listing.pop("job_id")]["listings"].append(listing)
    return list(jobs.values())
