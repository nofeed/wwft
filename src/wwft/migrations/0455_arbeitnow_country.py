"""Every Arbeitnow listing was stored as German; the next fetch reads the country each ad names."""

import sqlite3

from wwft.jobs import forget_countries


def migrate(conn: sqlite3.Connection) -> None:
    forget_countries(conn, "arbeitnow")
