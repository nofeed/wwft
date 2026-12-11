"""The `extract` pipeline stage: each candidate's extraction, kept per job until its text changes."""

import hashlib
import json
import sqlite3
from contextlib import suppress
from functools import cache
from importlib.resources import files
from typing import Any

from pydantic import ValidationError

from wwft.db import now
from wwft.extraction import Extraction, extract
from wwft.packs import installed_packs
from wwft.pipeline import Candidate, PipelineContext

EXTRACTOR_VERSION = 3  # bump when extractor code changes what it returns for the same text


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
        job["title"],
        job["company"] or "",
        job["description"],
    )
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def stored_extraction(conn: sqlite3.Connection, job: dict[str, Any]) -> Extraction:
    """The job's extraction: the stored one while its text is unchanged, else a fresh one, stored."""
    digest = _content_hash(job)
    row = conn.execute(
        "SELECT content_hash, extraction FROM extractions WHERE job_id = ?", (job["id"],)
    ).fetchone()
    if row and row["content_hash"] == digest:
        with suppress(ValidationError):
            return Extraction.model_validate_json(row["extraction"])
    found = extract(job)
    with conn:
        conn.execute(
            "INSERT INTO extractions (job_id, content_hash, extraction, extracted_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(job_id) DO UPDATE SET content_hash = excluded.content_hash, "
            "extraction = excluded.extraction, extracted_at = excluded.extracted_at",
            (job["id"], digest, found.model_dump_json(), now()),
        )
    return found


async def extract_stage(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    for candidate in candidates:
        candidate.job["extraction"] = stored_extraction(ctx.store.conn, candidate.job)
    return candidates
