"""Lane C: deal_breakers (and a platform_denylist, if one was stored) become blacklist entries, once.

Each layer (global, profile:<n>, search:<n>) moves into its own lists.blacklist. A move is a logged change
with a learning-log item, so it is reported and `revert_learning` undoes it; values that make no valid
entry are left out and named in that item's evidence. Idempotent: the old keys are deleted.
"""

import json
import sqlite3
from typing import Any

from pydantic import ValidationError

from wwft.db import now
from wwft.layers import field_key, split_key
from wwft.settings import ListEntry, write_preference

OLD_KEYS = {"deal_breakers": "keyword", "platform_denylist": "platform"}
LIST = "lists.blacklist"


def _entries(field: str, values: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    key = split_key(field)[1]
    valid, skipped = [], []
    for value in values:
        entry = {"kind": OLD_KEYS[key], "value": value, "reason": f"from your old {key}", "added_at": now()}
        try:
            valid.append(ListEntry.model_validate(entry).model_dump())
        except ValidationError:
            skipped.append(value)
    return valid, skipped


def migrate(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT field, value FROM preferences WHERE value IS NOT NULL").fetchall()
    old = [row for row in rows if split_key(row["field"])[1] in OLD_KEYS]
    by_layer: dict[str, list[tuple[str, list[str]]]] = {}
    for row in old:
        by_layer.setdefault(split_key(row["field"])[0], []).append((row["field"], json.loads(row["value"])))
    for layer, fields in by_layer.items():
        moved, skipped = [], []
        for field, values in fields:
            valid, bad = _entries(field, values)
            moved += valid
            skipped += bad
        target = field_key(layer, LIST)
        stored = conn.execute("SELECT value FROM preferences WHERE field = ?", (target,)).fetchone()
        if moved:
            entries = json.loads(stored["value"]) if stored else []
            change_id = write_preference(conn, target, [*entries, *moved], "migration", None)
            evidence = {"job_ids": [], "layer": layer, "old": dict(fields), "skipped": skipped}
            conn.execute(
                "INSERT INTO learned_rules (kind, payload, evidence, status, change_id, created_at) "
                "VALUES ('migration', ?, ?, 'active', ?, ?)",
                (json.dumps({"entries": moved}), json.dumps(evidence), change_id, now()),
            )
    conn.executemany("DELETE FROM preferences WHERE field = ?", [(row["field"],) for row in old])
