"""Arbeitnow states no country: the one stored for its listings was assumed."""

import sqlite3

from wwft.jobs import refresh_job


def migrate(conn: sqlite3.Connection) -> None:
    conn.execute(
        "UPDATE job_sources SET fields = json_set(fields, '$.country', NULL) WHERE source = 'arbeitnow'"
    )
    for row in conn.execute("SELECT DISTINCT job_id FROM job_sources WHERE source = 'arbeitnow'").fetchall():
        refresh_job(conn, row["job_id"])
