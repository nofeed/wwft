"""Markets for setups that relied on the old `it` default, and evidence for jobs tagged before Brief 1.

Idempotent: markets is only derived while unknown, and evidence only added where it is missing.
"""

import json
import sqlite3

from wwft.jobs import phrase_work_mode
from wwft.packs import installed_packs, load_packs, markets_for
from wwft.settings import current, work_mode_phrases, write_preference


def _derive_markets(conn: sqlite3.Connection) -> None:
    row = conn.execute("SELECT value, source FROM preferences WHERE field = 'locations'").fetchone()
    locations = json.loads(row["value"]) if row and row["value"] else []
    if current(conn, "markets") is not None or not locations:
        return
    found = markets_for(locations, installed_packs())
    if found:
        evidence = list(dict.fromkeys(where for matched in found.values() for where in matched))
        write_preference(conn, "markets", list(found), "migration", evidence)


def _add_evidence(conn: sqlite3.Connection) -> None:
    """Jobs whose work mode the wording explains get that wording as evidence; nothing else changes."""
    markets = current(conn, "markets") or []
    phrases = work_mode_phrases(conn, load_packs(markets))
    rows = conn.execute(
        "SELECT id, title, description, remote FROM jobs WHERE remote_evidence IS NULL"
    ).fetchall()
    for row in rows:
        mode, evidence = phrase_work_mode(f"{row['title']} {row['description']}", phrases)
        if evidence and row["remote"] in ("unknown", mode):
            conn.execute(
                "UPDATE jobs SET remote = ?, remote_evidence = ? WHERE id = ?",
                (mode, json.dumps(evidence), row["id"]),
            )


def migrate(conn: sqlite3.Connection) -> None:
    _derive_markets(conn)
    _add_evidence(conn)
