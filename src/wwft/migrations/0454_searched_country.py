"""Adzuna and Jooble listings were stored with the country searched, which their ads may not state."""

import sqlite3

from wwft.jobs import restate


def migrate(conn: sqlite3.Connection) -> None:
    for source in ("adzuna", "jooble"):
        restate(conn, source, "country", lambda _: None)
