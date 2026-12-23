"""Structured pay gets its period: Adzuna's states none, every other source's was yearly."""

import sqlite3

from wwft.jobs import refresh_job


def migrate(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE jobs ADD COLUMN pay_period TEXT")
    conn.execute(
        "UPDATE job_sources SET fields = json_set(fields, '$.pay_period', "
        "CASE source WHEN 'adzuna' THEN 'unknown' ELSE 'year' END) WHERE fields IS NOT NULL"
    )
    for row in conn.execute(
        "SELECT id FROM jobs WHERE coalesce(salary_min, salary_max) IS NOT NULL"
    ).fetchall():
        refresh_job(conn, row["id"])
