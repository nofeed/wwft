"""Setups made before work_rights existed: say once that it is unset, with what the locations suggest.

Idempotent: the notice is only left while work_rights is unknown, and showing it removes it.
"""

import sqlite3

from wwft.db import set_notice
from wwft.onboarding import work_rights_from_locations
from wwft.packs import PackError
from wwft.settings import current, setup_complete


def migrate(conn: sqlite3.Connection) -> None:
    if not setup_complete(conn) or current(conn, "work_rights") is not None:
        return
    try:
        suggested, _ = work_rights_from_locations(conn)
    except PackError:  # a broken plugin pack: the notice suggests nothing
        suggested = []
    set_notice(conn, "work_rights.unset", suggested)
