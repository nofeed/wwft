"""Dedupe keys with title gender forms dropped ("Sviluppatore/a", "(m/f)"); jobs that now share a key merge.

Each key is computed afresh from the job's company and title and its first listing's location, as a fetch
would, when those inputs give the stored key without dropping forms; any other job keeps its key (no
company, or a listing stored before it recorded a location). Running it again changes nothing.
"""

import sqlite3

from wwft.companies import legal_forms
from wwft.db import set_notice
from wwft.jobs import absorb, city, first_listing, gender_forms, listing_key, rekey
from wwft.packs import PackError, installed_packs, load_packs
from wwft.settings import current


def _merge(conn: sqlite3.Connection, kept: int, other: int) -> None:
    """Applications and feedback (lane C, after 0008) follow the merged job to the one kept."""
    for table in ("applications", "feedback"):
        conn.execute(f"UPDATE {table} SET job_id = ? WHERE job_id = ?", (kept, other))  # noqa: S608 - the table names are the two above
    absorb(conn, kept, other)


def migrate(conn: sqlite3.Connection) -> None:
    try:
        forms = gender_forms(installed_packs())
        legal = legal_forms(load_packs(current(conn, "markets") or []))
    except PackError:  # a broken plugin pack: keys stay as they are
        return

    plain = gender_forms([])

    def key_of(row: sqlite3.Row) -> str:
        place = city(first_listing(conn, row["id"]).get("location"))
        if (
            not row["company"]
            or listing_key(row["company"], row["title"], place, legal, plain) != row["dedupe_key"]
        ):
            return str(row["dedupe_key"])  # not the inputs its key was made from: keep it
        return listing_key(row["company"], row["title"], place, legal, forms)

    if merged := rekey(conn, key_of, _merge):
        set_notice(conn, "jobs.merged_titles", merged)
