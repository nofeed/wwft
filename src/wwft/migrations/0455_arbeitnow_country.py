"""Every Arbeitnow listing was stored as German; each now has the country its ad names."""

import sqlite3

from wwft.jobs import restate
from wwft.sources.arbeitnow import country_of


def migrate(conn: sqlite3.Connection) -> None:
    restate(conn, "arbeitnow", "country", country_of)
