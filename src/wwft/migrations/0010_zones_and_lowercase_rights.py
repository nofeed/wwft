"""Time zones move out of stated hiring regions into their own column; work_rights are stored lowercase.

Idempotent: the column is added once, a split region has no zone left to move, and lowercase stays
lowercase.
"""

import json
import sqlite3

from wwft.eligibility import split_zone
from wwft.jobs import refresh_job


def _split_zones(conn: sqlite3.Connection) -> None:
    have = {column["name"] for column in conn.execute("PRAGMA table_info(jobs)")}
    for column in ("stated_zone", "work_mode_note"):
        if column not in have:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")
    changed = set()
    for row in conn.execute("SELECT id, job_id, fields FROM job_sources").fetchall():
        fields = json.loads(row["fields"])
        region, zone = split_zone(fields.get("hiring_region"))
        if zone:
            fields |= {"hiring_region": region, "stated_zone": zone}
            conn.execute("UPDATE job_sources SET fields = ? WHERE id = ?", (json.dumps(fields), row["id"]))
            changed.add(row["job_id"])
    for job_id in changed:
        refresh_job(conn, job_id)


def migrate(conn: sqlite3.Connection) -> None:
    _split_zones(conn)
    conn.execute(
        "UPDATE preferences SET value = lower(value) WHERE field = 'work_rights' AND value IS NOT NULL"
    )
