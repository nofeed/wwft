"""Dedupe keys with accents and apostrophes folded; jobs that now share a key merge into the oldest.

Idempotent: a folded key folds to itself, and a merged job is gone.
"""

import sqlite3

from wwft.claims import normalize
from wwft.db import set_notice
from wwft.jobs import absorb, rekey


def migrate(conn: sqlite3.Connection) -> None:
    merged = rekey(
        conn, lambda row: normalize(row["dedupe_key"]) if row["company"] else row["dedupe_key"], absorb
    )
    if merged:
        set_notice(conn, "jobs.merged", merged)
