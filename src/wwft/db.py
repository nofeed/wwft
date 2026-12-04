"""SQLite connection and numbered migrations (SQL files or Python modules) tracked in PRAGMA user_version."""

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from importlib import import_module
from importlib.resources import files

from wwft.paths import Paths


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


# SQL text, or a Python step `migrate(conn)` that must not commit: the runner wraps it in one transaction.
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


def _apply(conn: sqlite3.Connection, number: int, step: Migration) -> None:
    if isinstance(step, str):
        try:
            conn.executescript(f"BEGIN;\n{step}\nPRAGMA user_version = {number};\nCOMMIT;")
        except sqlite3.Error:
            conn.execute("ROLLBACK")
            raise
        return
    conn.execute("BEGIN")
    with conn:  # commits, or rolls back on any error
        step(conn)
        conn.execute(f"PRAGMA user_version = {number}")


def migrate(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, step in migrations():
        if number > current:
            _apply(conn, number, step)


def inserted_id(cursor: sqlite3.Cursor) -> int:
    assert cursor.lastrowid is not None  # always set after an INSERT
    return cursor.lastrowid


def open_db(paths: Paths) -> sqlite3.Connection:
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(paths.db_file)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn)
    return conn


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
