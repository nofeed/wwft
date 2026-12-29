"""SQLite connection and numbered migrations (SQL files or Python modules), recorded in schema_migrations."""

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from importlib import import_module
from importlib.resources import files
from pathlib import Path
from typing import Any

from wwft.paths import Paths, private_dir, private_file


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


# Migration numbers: core 1-99, then one block per lane. A lane creates its own tables or adds nullable
# columns to `jobs`, and never edits another range's migration. Applied numbers are recorded, so a number
# below the highest applied one still runs.
MIGRATION_RANGES = {
    "core": range(1, 100),
    **{lane: range(start, start + 50) for lane, start in zip("ABCDEFGH", range(100, 500, 50), strict=True)},
}

# SQL text, or a Python step `migrate(conn)` that must not commit: the runner runs every pending step in
# one transaction.
Migration = str | Callable[[sqlite3.Connection], None]


def migrations() -> list[tuple[int, Migration]]:
    found: list[tuple[int, Migration]] = []
    for entry in files("wwft.migrations").iterdir():
        number = entry.name.split("_", 1)[0]
        if not number.isdigit():
            continue
        if entry.name.endswith(".sql"):
            found.append((int(number), entry.read_text(encoding="utf-8")))
        elif entry.name.endswith(".py"):
            module = import_module(f"wwft.migrations.{entry.name.removesuffix('.py')}")
            found.append((int(number), module.migrate))
    return sorted(found, key=lambda item: item[0])


def _statements(script: str) -> list[str]:
    statements, pending = [], ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            statements.append(pending)
            pending = ""
    return statements


def _backup(conn: sqlite3.Connection, version: int) -> None:
    """Copy the database next to itself before an upgrade rewrites it."""
    (_, _, path) = conn.execute("PRAGMA database_list").fetchone()
    if path:  # read through a second connection: this one holds the write lock
        private_file(Path(f"{path}.bak-{version}"))
        with (
            closing(sqlite3.connect(path)) as source,
            closing(sqlite3.connect(f"{path}.bak-{version}")) as to,
        ):
            source.backup(to)


def migrate(conn: sqlite3.Connection) -> None:
    """Apply every migration not yet recorded, in numeric order, under a write lock."""
    conn.execute("BEGIN IMMEDIATE")
    with conn:  # commits, or rolls back every step on any error
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (number INTEGER PRIMARY KEY)")
        done = {row[0] for row in conn.execute("SELECT number FROM schema_migrations")}
        pending = [(number, step) for number, step in migrations() if number not in done]
        if not pending:
            return
        if done:
            _backup(conn, max(done))
        for number, step in pending:
            if isinstance(step, str):
                for statement in _statements(step):
                    conn.execute(statement)
            else:
                step(conn)
            conn.execute("INSERT INTO schema_migrations VALUES (?)", (number,))
        conn.execute(f"PRAGMA user_version = {max(done | {number for number, _ in pending})}")


def inserted_id(cursor: sqlite3.Cursor) -> int:
    assert cursor.lastrowid is not None  # noqa: S101 - narrows the type: always set after an INSERT
    return cursor.lastrowid


def open_db(paths: Paths) -> sqlite3.Connection:
    private_dir(paths.data_dir, "wwft.db*")
    private_dir(paths.resumes_dir, "?" * 64 + ".*")  # the names store_resume gives, a sha256
    private_file(paths.db_file)  # SQLite gives its -wal, -shm and -journal files the same mode
    conn = sqlite3.connect(paths.db_file, timeout=5)  # another process holding the lock: wait, don't fail
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn)
    return conn


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _put_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    with conn:
        _put_meta(conn, key, value)


def set_notice(conn: sqlite3.Connection, name: str, value: Any) -> None:
    """Something to tell the user once, in the next result; inside the caller's transaction."""
    _put_meta(conn, f"notice.{name}", json.dumps(value))


def pop_notices(conn: sqlite3.Connection) -> dict[str, Any]:
    with conn:
        rows = conn.execute("DELETE FROM meta WHERE key LIKE 'notice.%' RETURNING key, value").fetchall()
    return {row["key"].removeprefix("notice."): json.loads(row["value"]) for row in rows}
