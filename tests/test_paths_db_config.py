import json
import os
import sqlite3
import stat

import pytest

from wwft import config, db
from wwft.budget import last_fetch
from wwft.paths import resolve_paths
from wwft.settings import current, unreported_changes


def test_wwft_home_overrides_all_three_folders(wwft_home):
    paths = resolve_paths()
    assert (paths.config_dir, paths.data_dir, paths.cache_dir) == (
        wwft_home / "config",
        wwft_home / "data",
        wwft_home / "cache",
    )
    assert paths.db_file == wwft_home / "data" / "wwft.db"


def test_platformdirs_folders_without_wwft_home(monkeypatch):
    monkeypatch.delenv("WWFT_HOME")
    paths = resolve_paths()
    assert all(p.name in ("wwft", "Cache") for p in (paths.config_dir, paths.data_dir, paths.cache_dir))
    assert "wwft" in str(paths.cache_dir)


def test_migrations_run_once_and_set_user_version():
    paths = resolve_paths()
    conn = db.open_db(paths)
    latest = db.migrations()[-1][0]
    assert conn.execute("PRAGMA user_version").fetchone()[0] == latest
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"resumes", "preferences", "preference_changes", "meta"} <= tables
    conn.close()
    db.open_db(paths).close()


def test_failed_migration_rolls_back(monkeypatch):
    conn = db.open_db(resolve_paths())
    latest = db.migrations()[-1][0]
    monkeypatch.setattr(db, "migrations", lambda: [(99, "CREATE TABLE half (x);\nNOT SQL;")])
    with pytest.raises(sqlite3.Error):
        db.migrate(conn)
    assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name = 'half'").fetchone()[0] == 0
    assert conn.execute("PRAGMA user_version").fetchone()[0] == latest
    conn.close()


def test_keys_round_trip_with_env_override(monkeypatch):
    paths = resolve_paths()
    assert config.get_key(paths, "adzuna", "app_id") is None
    config.set_key(paths, "adzuna", "app_id", "test-id")
    assert config.get_key(paths, "adzuna", "app_id") == "test-id"
    monkeypatch.setenv("WWFT_ADZUNA_APP_ID", "from-env")
    assert config.get_key(paths, "adzuna", "app_id") == "from-env"
    config.set_key(paths, "adzuna", "app_id", None)
    monkeypatch.delenv("WWFT_ADZUNA_APP_ID")
    assert config.get_key(paths, "adzuna", "app_id") is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_config_file_is_private_on_posix():
    paths = resolve_paths()
    config.set_key(paths, "adzuna", "app_key", "test-key")
    assert stat.S_IMODE(paths.config_file.stat().st_mode) == 0o600


def test_chmod_is_skipped_off_posix(monkeypatch):
    paths = resolve_paths()
    monkeypatch.setattr(config.os, "name", "nt")
    calls = []
    monkeypatch.setattr(type(paths.config_file), "chmod", lambda self, mode: calls.append(mode))
    config.set_key(paths, "adzuna", "app_key", "test-key")
    assert calls == []


def test_python_migrations_run_in_one_transaction(monkeypatch):
    conn = db.open_db(resolve_paths())
    latest = db.migrations()[-1][0]

    def half_done(c):
        c.execute("CREATE TABLE half (x)")
        raise RuntimeError("step failed")

    monkeypatch.setattr(db, "migrations", lambda: [(98, half_done)])
    with pytest.raises(RuntimeError):
        db.migrate(conn)
    assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name = 'half'").fetchone()[0] == 0
    monkeypatch.setattr(db, "migrations", lambda: [(98, lambda c: c.execute("CREATE TABLE whole (x)"))])
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 98 > latest
    conn.close()


def test_upgrading_a_brief_1_database(monkeypatch):
    """Markets were never stored (the old default was it), settings had flat names, fetches one row each."""
    paths = resolve_paths()
    every = db.migrations()
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] <= 4])
    conn = db.open_db(paths)
    with conn:
        conn.execute(
            "INSERT INTO preferences VALUES ('locations', '[\"Torino\"]', 'user', NULL, 't'), "
            "('enabled_sources', '[\"lever\"]', 'user', NULL, 't')"
        )
        conn.execute("INSERT INTO source_fetches VALUES ('remotive', 'remote', '2026-12-01T00:00:00+00:00')")
        conn.execute(
            "INSERT INTO jobs (dedupe_key, title, remote, remote_evidence, description, first_seen_at, "
            "last_seen_at) VALUES ('a', 'Dev', 'hybrid', 'ibrido', 'Ruolo ibrido', 't', 't'), "
            "('b', 'Dev', 'hybrid', NULL, 'Ibrido, Torino', 't', 't'), "
            "('c', 'Dev', 'onsite', NULL, 'Full remote', 't', 't')"
        )
    conn.close()
    monkeypatch.setattr(db, "migrations", lambda: every)
    conn = db.open_db(paths)
    assert current(conn, "markets") == ["it"] and current(conn, "sources.enabled") == ["lever"]
    row = conn.execute("SELECT source, evidence FROM preferences WHERE field = 'markets'").fetchone()
    assert (row["source"], json.loads(row["evidence"])) == ("migration", ["Torino"])
    assert [change["field"] for change in unreported_changes(conn)] == ["markets"]
    jobs = conn.execute("SELECT dedupe_key, remote, remote_evidence FROM jobs ORDER BY id").fetchall()
    assert [tuple(r) for r in jobs] == [
        ("a", "hybrid", '["ibrido"]'), ("b", "hybrid", '["ibrido"]'), ("c", "onsite", None),
    ]  # fmt: skip
    assert last_fetch(conn, "remotive", "remote") == "2026-12-01T00:00:00+00:00"
    conn.close()
