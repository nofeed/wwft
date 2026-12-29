"""Adzuna and Jooble listings were stored with the country searched, which their ads may not state."""

import sqlite3

from wwft.jobs import forget_countries


def migrate(conn: sqlite3.Connection) -> None:
    for source in ("adzuna", "jooble"):
        forget_countries(conn, source)
