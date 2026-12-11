"""Lane C: deal_breakers (and a platform_denylist, if one was stored) become blacklist entries, once.

The move is a logged change with a learning-log item, so it is reported and `revert_learning` undoes it.
Idempotent: the old keys are deleted, so a second run finds nothing.
"""

import json
import sqlite3

from wwft.db import now
from wwft.settings import write_preference

OLD_KEYS = {"deal_breakers": "keyword", "platform_denylist": "platform"}
LIST = "lists.blacklist"


def migrate(conn: sqlite3.Connection) -> None:
    old = {
        row["field"]: json.loads(row["value"])
        for row in conn.execute(
            f"SELECT field, value FROM preferences WHERE field IN ({','.join('?' * len(OLD_KEYS))}) "
            "AND value IS NOT NULL",
            list(OLD_KEYS),
        )
    }
    conn.execute(f"DELETE FROM preferences WHERE field IN ({','.join('?' * len(OLD_KEYS))})", list(OLD_KEYS))
    moved = [
        {"kind": OLD_KEYS[field], "value": value, "reason": f"from your old {field}", "added_at": now(),
         "source": "user"}
        for field, values in old.items()
        for value in values
    ]  # fmt: skip
    if not moved:
        return
    row = conn.execute("SELECT value FROM preferences WHERE field = ?", (LIST,)).fetchone()
    entries = json.loads(row["value"]) if row else []
    change_id = write_preference(conn, LIST, [*entries, *moved], "migration", None)
    conn.execute(
        "INSERT INTO learned_rules (kind, payload, evidence, status, change_id, created_at) "
        "VALUES ('migration', ?, ?, 'active', ?, ?)",
        (json.dumps({"entries": moved}), json.dumps({"job_ids": [], "old": old}), change_id, now()),
    )
