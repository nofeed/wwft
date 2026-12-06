"""Markets for setups that relied on the old `it` default, and evidence for jobs tagged before Brief 1.

Idempotent: markets is only derived while unknown, and evidence only added where it is missing.
"""

import json
import sqlite3

from wwft.jobs import phrase_work_mode
from wwft.onboarding import markets_from_locations
from wwft.packs import PackError, load_packs
from wwft.settings import current, work_mode_phrases, write_preference


def _derive_markets(conn: sqlite3.Connection) -> None:
    try:
        markets, evidence = markets_from_locations(conn)
    except PackError:  # a broken plugin pack: markets stays unknown and the next search asks
        return
    if markets:
        write_preference(conn, "markets", markets, "migration", evidence)


def _add_evidence(conn: sqlite3.Connection) -> None:
    """Jobs with no work mode get the wording found in them as evidence; no mode changes."""
    try:
        phrases = work_mode_phrases(conn, load_packs(current(conn, "markets") or []))
    except PackError:
        return
    rows = conn.execute(
        "SELECT id, title, description FROM jobs WHERE remote = 'unknown' AND remote_evidence IS NULL"
    ).fetchall()
    for row in rows:
        _, evidence = phrase_work_mode(f"{row['title']} {row['description']}", phrases)
        if evidence:
            conn.execute(
                "UPDATE jobs SET remote_evidence = ? WHERE id = ?", (json.dumps(evidence), row["id"])
            )


def migrate(conn: sqlite3.Connection) -> None:
    _derive_markets(conn)
    _add_evidence(conn)
