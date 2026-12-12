"""Dedupe keys with title gender forms dropped ("Sviluppatore/a", "(m/f)"); jobs that now share a key merge.

Idempotent: a key without gender forms keeps its key. Only the title part of a key can hold one: company
names lose their punctuation and cities end at the first "(" or "/".
"""

import sqlite3

from wwft.jobs import gender_forms, normalize_title, rekey
from wwft.packs import PackError, load_packs
from wwft.settings import current


def migrate(conn: sqlite3.Connection) -> None:
    try:
        forms = gender_forms(load_packs(current(conn, "markets") or []))
    except PackError:  # a broken plugin pack: keys stay as they are
        return
    rekey(
        conn,
        lambda row: (
            "|".join(normalize_title(part, forms) for part in row["dedupe_key"].split("|"))
            if row["company"]
            else row["dedupe_key"]
        ),
    )
