"""The `extract` pipeline stage: each candidate's extraction, kept per job until its text changes."""

import asyncio
import hashlib
import json
import sqlite3
from contextlib import suppress
from functools import cache
from importlib.resources import files
from typing import Any

from pydantic import ValidationError

from wwft.db import now
from wwft.extraction import Extraction, extract, listing_text
from wwft.extraction.salary import pay_country
from wwft.packs import installed_packs
from wwft.pipeline import Candidate, PipelineContext

EXTRACTOR_VERSION = 15  # bump when extractor code changes what it returns for the same text


@cache
def _data_fingerprint() -> str:
    """A hash of the taxonomy and packs the extractors read: editing them invalidates stored results."""
    taxonomy = files("wwft").joinpath("skills.json").read_bytes()
    packs = json.dumps([pack.model_dump(mode="json") for pack in installed_packs()], sort_keys=True)
    return hashlib.sha256(taxonomy + packs.encode()).hexdigest()


def _content_hash(job: dict[str, Any]) -> str:
    parts = (
        str(EXTRACTOR_VERSION),
        _data_fingerprint(),
        job["company"] or "",
        pay_country(job) or "",
        listing_text(job),
    )
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _stored(conn: sqlite3.Connection, job_id: int, digest: str) -> Extraction | None:
    """The job's stored extraction while its text is unchanged."""
    row = conn.execute(
        "SELECT content_hash, extraction FROM extractions WHERE job_id = ?", (job_id,)
    ).fetchone()
    if row and row["content_hash"] == digest:
        with suppress(ValidationError):
            return Extraction.model_validate_json(row["extraction"])
    return None


def _store(conn: sqlite3.Connection, job_id: int, digest: str, found: Extraction) -> None:
    with conn:
        conn.execute(
            "INSERT INTO extractions (job_id, content_hash, extraction, extracted_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(job_id) DO UPDATE SET content_hash = excluded.content_hash, "
            "extraction = excluded.extraction, extracted_at = excluded.extracted_at",
            (job_id, digest, found.model_dump_json(), now()),
        )


async def extract_stage(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    """Fresh extractions run in one worker thread; the connection is only used here, on the loop's thread."""
    conn = ctx.store.conn
    digests = [_content_hash(c.job) for c in candidates]
    known = [_stored(conn, c.job["id"], digest) for c, digest in zip(candidates, digests, strict=True)]
    missing = [c.job for c, found in zip(candidates, known, strict=True) if found is None]
    fresh = iter(await asyncio.to_thread(list, map(extract, missing)))
    for candidate, digest, found in zip(candidates, digests, known, strict=True):
        if found is None:
            found = next(fresh)
            _store(conn, candidate.job["id"], digest, found)
        candidate.job["extraction"] = found
    return candidates
