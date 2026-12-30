"""Every Arbeitnow listing was stored as German; each now has the country its ad names."""

import sqlite3

from wwft.jobs import restate_countries
from wwft.sources.arbeitnow import country_of


def migrate(conn: sqlite3.Connection) -> None:
    restate_countries(conn, "arbeitnow", country_of)
