import os
import sqlite3
import stat

import pytest

from wwft import config, db
from wwft.paths import resolve_paths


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
