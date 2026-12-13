"""Lane C: deal_breakers (and a platform_denylist, if one was stored) become blacklist entries, once.

Each layer (global, profile:<n>, search:<n>) moves into its own blacklist, with a learning-log item that
`revert_learning` undoes, and a notice in the next search. Values that make no valid entry are left out and
named in that item's evidence. Idempotent: the old keys are deleted, whatever their value.
"""

import json
import sqlite3

from pydantic import ValidationError

from wwft.db import inserted_id, now, set_notice
from wwft.layers import split_key
from wwft.lists import ListChange, add_entry, entry_label, find_entry

OLD_KEYS = {"deal_breakers": "keyword", "platform_denylist": "platform"}


def _move(
    conn: sqlite3.Connection, layer: str, field: str, values: list[str], learned_id: int
) -> tuple[list[ListChange], list[str]]:
    key = split_key(field)[1]
    moved, skipped = [], []
    for value in values:
        entry = {"which": "blacklist", "action": "add", "kind": OLD_KEYS[key], "value": value}
        try:
            change = ListChange.model_validate(entry | {"reason": f"from your old {key}", "layer": layer})
        except ValidationError:
            skipped.append(value)
            continue
        if not find_entry(conn, change):
            add_entry(conn, change, "migration", learned_id)
            moved.append(change)
    return moved, skipped


def migrate(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT field, value FROM preferences").fetchall()
    old = [row for row in rows if split_key(row["field"])[1] in OLD_KEYS]
    by_layer: dict[str, list[tuple[str, list[str]]]] = {}
    for row in old:
        by_layer.setdefault(split_key(row["field"])[0], []).append(
            (row["field"], json.loads(row["value"] or "[]"))
        )
    announced: list[str] = []
    for layer, fields in by_layer.items():
        cursor = conn.execute(
            "INSERT INTO learned_rules (kind, payload, evidence, status, created_at) "
            "VALUES ('migration', '{}', '{}', 'applied', ?)",
            (now(),),
        )
        learned_id = inserted_id(cursor)
        moved, skipped = [], []
        for field, values in fields:
            done, bad = _move(conn, layer, field, values, learned_id)
            moved += done
            skipped += bad
        if not moved:
            conn.execute("DELETE FROM learned_rules WHERE id = ?", (learned_id,))
            continue
        announced += [entry_label(change) for change in moved]
        keys = [key for key, kind in OLD_KEYS.items() if any(change.kind == kind for change in moved)]
        payload = {"entries": [change.model_dump() for change in moved], "from": keys}
        evidence = {"job_ids": [], "layer": layer, "old": dict(fields), "skipped": skipped}
        conn.execute(
            "UPDATE learned_rules SET payload = ?, evidence = ? WHERE id = ?",
            (json.dumps(payload), json.dumps(evidence), learned_id),
        )
    if announced:
        set_notice(conn, "lists.migrated", list(dict.fromkeys(announced)))
    conn.executemany("DELETE FROM preferences WHERE field = ?", [(row["field"],) for row in old])
