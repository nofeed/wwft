import errno
import json
import os
import sqlite3
import stat
from contextlib import closing
from importlib import import_module
from pathlib import Path

import pytest
from support.stored import store_job

from wwft import config, db
from wwft.budget import last_fetch
from wwft.companies import legal_forms
from wwft.jobs import dedupe_key, gender_forms
from wwft.packs import installed_packs, load_packs
from wwft.packs.localities import Gazetteer
from wwft.paths import private_dir, private_file, resolve_paths
from wwft.resume import Resume, store_resume
from wwft.settings import current, mark_setup_complete, open_store, unreported_changes, write_preference
from wwft.sources import Job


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


def test_the_prefill_source_migration_keeps_rows_and_allows_prefill(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    every = db.migrations()
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] < 11])
    db.migrate(conn)
    conn.execute("INSERT INTO preferences VALUES ('skills', '[\"go\"]', 'user', NULL, '2026-01-01')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO preferences VALUES ('remote', '\"any\"', 'prefill', NULL, '2026-01-01')")
    conn.commit()
    monkeypatch.setattr(db, "migrations", lambda: every)
    db.migrate(conn)
    row = conn.execute("SELECT field, value, source FROM preferences").fetchone()
    assert tuple(row) == ("skills", '["go"]', "user")
    conn.execute("INSERT INTO preferences VALUES ('remote', '\"any\"', 'prefill', NULL, '2026-01-01')")
    conn.close()


def test_an_empty_markets_list_becomes_unknown_in_every_layer(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    every = db.migrations()
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] < 451])
    db.migrate(conn)
    rows = [("markets", "[]"), ("profile:home/markets", "[]"), ("profile:away/markets", '["it"]'),
            ("search:x/markets", "[]"), ("locations", "[]")]  # fmt: skip
    conn.executemany("INSERT INTO preferences VALUES (?, ?, 'user', NULL, '2026-01-01')", rows)
    conn.commit()
    monkeypatch.setattr(db, "migrations", lambda: every)
    db.migrate(conn)
    kept = {tuple(row) for row in conn.execute("SELECT field, value FROM preferences")}
    assert kept == {("profile:away/markets", '["it"]'), ("locations", "[]")}
    conn.close()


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


@pytest.fixture
def usual_umask():
    before = os.umask(0o022)  # new files are readable by everyone unless wwft says otherwise
    yield
    os.umask(before)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
@pytest.mark.parametrize("made_earlier", [False, True])
def test_the_database_its_copies_and_the_resumes_are_private(usual_umask, monkeypatch, made_earlier):
    paths, every = resolve_paths(), db.migrations()
    monkeypatch.setattr(db, "migrations", lambda: every[:-1])
    db.open_db(paths).close()
    if made_earlier:
        for name in ("wwft.db", "wwft.db.bak-1", f"resumes/{'1' * 64}.pdf"):
            (paths.data_dir / name).touch()
            (paths.data_dir / name).chmod(0o644)
        paths.data_dir.chmod(0o755)
        paths.resumes_dir.chmod(0o755)
    monkeypatch.setattr(db, "migrations", lambda: every)
    with open_store() as store:
        store.conn.execute("PRAGMA journal_mode = WAL")
        store.conn.execute("CREATE TABLE written (id)")
        store_resume(store, Resume("cv.txt", "text", "Rome", b"Rome"))
        found = [paths.data_dir, *paths.data_dir.rglob("*")]
        modes = {str(path.relative_to(paths.data_dir)): stat.S_IMODE(path.stat().st_mode) for path in found}
    assert modes.pop(".") == modes.pop("resumes") == 0o700
    assert set(modes.values()) == {0o600}
    assert {"wwft.db", "wwft.db-wal", "wwft.db-shm", f"wwft.db.bak-{every[-2][0]}"} <= modes.keys()
    assert any(name.startswith("resumes/") for name in modes)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_opening_leaves_other_files_links_and_the_modification_time_alone(tmp_path):
    paths = resolve_paths()
    db.open_db(paths).close()
    outside = tmp_path / "outside.pdf"
    others = [outside, paths.data_dir / "notes.txt", paths.resumes_dir / "mine.pdf"]
    for path in others:
        path.touch()
        path.chmod(0o644)
    (paths.resumes_dir / f"{'0' * 64}.pdf").symlink_to(outside)
    os.utime(paths.db_file, (1, 1))
    db.open_db(paths).close()
    assert [stat.S_IMODE(path.stat().st_mode) for path in others] == [0o644] * 3
    assert paths.db_file.stat().st_mtime == 1


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
@pytest.mark.parametrize("code", [errno.EPERM, errno.ENOTSUP, errno.ENOENT])
def test_files_that_cannot_be_made_private_do_not_stop_wwft(monkeypatch, code):
    def refuse(path, mode):
        raise OSError(code, os.strerror(code), str(path))

    monkeypatch.setattr(Path, "chmod", refuse)
    with open_store() as store:
        store_resume(store, Resume("cv.txt", "text", "Rome", b"Rome"))
        assert len(list(store.paths.resumes_dir.iterdir())) == 1


def test_chmod_is_skipped_off_posix(monkeypatch):
    paths = resolve_paths()
    monkeypatch.setattr(os, "name", "nt")
    calls = []
    monkeypatch.setattr(type(paths.config_file), "chmod", lambda self, mode: calls.append(mode))
    config.set_key(paths, "adzuna", "app_key", "test-key")
    private_dir(paths.data_dir, "*")
    private_file(paths.db_file)
    assert calls == []


def test_python_migrations_run_in_one_transaction(monkeypatch):
    conn = db.open_db(resolve_paths())
    latest = db.migrations()[-1][0]

    def half_done(c):
        c.execute("CREATE TABLE half (x)")
        raise RuntimeError("step failed")

    monkeypatch.setattr(db, "migrations", lambda: [(999, half_done)])
    with pytest.raises(RuntimeError):
        db.migrate(conn)
    assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name = 'half'").fetchone()[0] == 0
    monkeypatch.setattr(db, "migrations", lambda: [(999, lambda c: c.execute("CREATE TABLE whole (x)"))])
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 999 > latest
    conn.close()


def test_upgrading_a_brief_1_database(monkeypatch):
    """Markets were never stored (the old default was it), settings had flat names, fetches one row each,
    and dedupe keys kept accents."""
    paths = resolve_paths()
    every = db.migrations()
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] <= 4])
    conn = db.open_db(paths)
    with conn:
        conn.execute(
            "INSERT INTO preferences VALUES ('locations', '[\"Torino\"]', 'user', NULL, 't'), "
            "('enabled_sources', '[\"lever\"]', 'user', NULL, 't')"
        )
        conn.execute("INSERT INTO preference_changes (field, new_value, source, changed_at) "
                     "VALUES ('locations', '[\"Torino\"]', 'user', 't')")  # fmt: skip
        conn.execute("INSERT INTO source_fetches VALUES ('remotive', 'remote', '2026-12-01T00:00:00+00:00')")
        conn.execute(
            "INSERT INTO jobs (dedupe_key, title, company, remote, remote_evidence, salary_min, description, "
            "first_seen_at, last_seen_at) VALUES "
            "('a', 'Dev', NULL, 'hybrid', 'ibrido', NULL, 'Ruolo ibrido', 't', 't'), "
            "('b', 'Dev', NULL, 'hybrid', NULL, NULL, 'Ibrido, Torino', 't', 't'), "
            "('c', 'Dev', NULL, 'unknown', NULL, NULL, 'Lavoro ibrido', 't', 't'), "
            "('acme|dev|forlì', 'Dev', 'Acme', 'onsite', NULL, 40000, 'Sede Forlì', '1', '1'), "
            "('acme|dev|forli', 'Dev', 'Acme', 'onsite', NULL, 45000, 'Sede Forli', '2', '2')"
        )
        conn.execute(
            "INSERT INTO job_sources (job_id, source, source_id, scope, url, raw, first_seen_at, "
            "last_seen_at) "
            "VALUES (4, 'adzuna', '1', 'it', 'https://a/1', '{}', '1', '1'), "
            "(5, 'remotive', '2', 'remote', 'https://r/2', '{}', '2', '2')"
        )
    conn.close()
    monkeypatch.setattr(db, "migrations", lambda: every)
    conn = db.open_db(paths)
    assert current(conn, "markets") == ["it"] and current(conn, "sources.enabled") == ["lever"]
    row = conn.execute("SELECT source, evidence FROM preferences WHERE field = 'markets'").fetchone()
    assert (row["source"], json.loads(row["evidence"])) == ("migration", ["Torino"])
    assert [change["field"] for change in unreported_changes(conn)] == ["markets"]
    jobs = conn.execute(
        "SELECT dedupe_key, remote, remote_evidence, disagree FROM jobs ORDER BY id"
    ).fetchall()
    assert [tuple(r) for r in jobs] == [
        ("a", "hybrid", '["ibrido"]', None),
        ("b", "hybrid", None, None),  # a source stated it: no evidence, never re-tagged
        ("c", "unknown", '["ibrido"]', None),  # evidence only; the mode stays
        ("acme|dev|forli", "onsite", None, '["salary_min"]'),
    ]
    listings = conn.execute("SELECT job_id, fields FROM job_sources ORDER BY id").fetchall()
    assert [(r["job_id"], json.loads(r["fields"])["salary_min"]) for r in listings] == [
        (4, 40000),
        (4, 45000),
    ]
    assert [r[0] for r in conn.execute("SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH 'Forli'")] == [4]
    assert db.pop_notices(conn) == {"jobs.merged": 1} and db.pop_notices(conn) == {}
    assert last_fetch(conn, "remotive", "remote") == "2026-12-01T00:00:00+00:00"
    conn.close()
    with closing(sqlite3.connect(paths.db_file.with_name("wwft.db.bak-4"))) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 4
    assert sorted(p.name for p in paths.data_dir.glob("wwft.db.bak-*")) == ["wwft.db.bak-4"]


@pytest.mark.parametrize(("setup_done", "notices"), [(True, {"work_rights.unset": ["eu"]}), (False, {})])
def test_an_existing_setup_is_told_once_that_work_rights_is_unset(monkeypatch, setup_done, notices):
    paths = resolve_paths()
    every = db.migrations()
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] <= 8])
    conn = db.open_db(paths)
    write_preference(conn, "locations", ["Torino"], "user", None)
    if setup_done:
        mark_setup_complete(conn)
    conn.close()
    monkeypatch.setattr(db, "migrations", lambda: every)
    conn = db.open_db(paths)
    assert db.pop_notices(conn) == notices
    conn.close()


def test_upgrading_keeps_only_the_countries_ads_state(store):
    for source in ("adzuna", "arbeitnow", "jooble", "lever"):
        raw = {"description": "Find Jobs in the United Kingdom on Arbeitnow"} if source == "arbeitnow" else {}
        store_job(store, source, title=source, country="DE", url=f"https://x/{source}", raw=raw)
    with store.conn:
        for number in (454, 455):
            dict(db.migrations())[number](store.conn)
    assert [tuple(row) for row in store.conn.execute("SELECT title, country FROM jobs ORDER BY title")] == [
        ("adzuna", None),
        ("arbeitnow", "GB"),
        ("jooble", None),
        ("lever", "DE"),
    ]


def test_upgrading_splits_stated_zones_and_lowercases_work_rights(monkeypatch):
    paths = resolve_paths()
    every = db.migrations()
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] <= 9])
    conn = db.open_db(paths)
    with conn:
        conn.execute("INSERT INTO preferences VALUES ('work_rights', '[\"EU\", \"ch\"]', 'user', NULL, 't')")
        conn.execute(
            "INSERT INTO jobs (dedupe_key, title, remote, hiring_region, description, first_seen_at, "
            "last_seen_at) VALUES ('a', 'Dev', 'remote', 'Europe, CET', '', 't', 't')"
        )
        conn.execute(
            "INSERT INTO job_sources (job_id, source, source_id, scope, url, raw, fields, first_seen_at, "
            "last_seen_at) VALUES (1, 'remotive', '1', 'remote', 'https://r/1', '{}', "
            '\'{"remote": "remote", "hiring_region": "Europe, CET"}\', \'t\', \'t\')'
        )
    conn.close()
    monkeypatch.setattr(db, "migrations", lambda: every)
    conn = db.open_db(paths)
    assert current(conn, "work_rights") == ["eu", "ch"]
    row = conn.execute("SELECT hiring_region, stated_zone FROM jobs").fetchone()
    assert tuple(row) == ("Europe", "CET")
    again = dict(every)[10]
    with conn:
        again(conn)  # idempotent: running it twice changes nothing
    assert tuple(conn.execute("SELECT hiring_region, stated_zone FROM jobs").fetchone()) == ("Europe", "CET")
    assert current(conn, "work_rights") == ["eu", "ch"]
    conn.close()


def test_a_second_process_waits_for_the_upgrade_and_finds_nothing_left(monkeypatch):
    paths = resolve_paths()
    db.open_db(paths).close()
    first = sqlite3.connect(paths.db_file, timeout=5, isolation_level=None)
    first.execute("BEGIN IMMEDIATE")
    second = sqlite3.connect(paths.db_file, timeout=0)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        db.migrate(second)
    first.execute("COMMIT")
    db.migrate(second)  # nothing pending: no error, no second backup
    assert list(paths.data_dir.glob("wwft.db.bak-*")) == []
    first.close()
    second.close()


def test_stored_adzuna_only_jobs_lose_their_ad_text(monkeypatch):
    paths = resolve_paths()
    every = db.migrations()
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] <= 11])
    conn = db.open_db(paths)
    with conn:
        conn.execute(
            "INSERT INTO jobs (dedupe_key, title, remote, description, first_seen_at, last_seen_at) VALUES "
            "('a', 'Dev', 'unknown', 'Sommario Adzuna', 't', 't'), "
            "('b', 'Dev', 'unknown', 'Testo Lever', 't', 't')"
        )
        conn.execute(
            "INSERT INTO job_sources (job_id, source, source_id, scope, url, raw, first_seen_at, "
            "last_seen_at, fields) VALUES "
            "(1, 'adzuna', '1', 'it', 'https://a/1', '{}', 't', 't', '{\"description\": \"Sommario A\"}'), "
            "(2, 'adzuna', '2', 'it', 'https://a/2', '{}', 't', 't', '{\"description\": \"Sommario\"}'), "
            "(2, 'lever', '3', 'prima', 'https://l/3', '{}', 't', 't', '{\"description\": \"Testo Lever\"}')"
        )
    conn.close()
    monkeypatch.setattr(db, "migrations", lambda: every)
    conn = db.open_db(paths)
    assert [tuple(r) for r in conn.execute("SELECT dedupe_key, description FROM jobs ORDER BY id")] == [
        ("a", ""),
        ("b", "Testo Lever"),  # an ATS copy keeps its text
    ]
    fields = conn.execute("SELECT source, fields FROM job_sources ORDER BY id")
    assert [(r["source"], json.loads(r["fields"])["description"]) for r in fields] == [
        ("adzuna", ""),
        ("adzuna", ""),
        ("lever", "Testo Lever"),
    ]
    assert [r[0] for r in conn.execute("SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH 'Sommario'")] == []
    conn.close()


def test_stored_greenhouse_and_workable_jobs_keep_only_a_stated_posting_date(monkeypatch):
    paths = resolve_paths()
    every = db.migrations()
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] <= 12])
    conn = db.open_db(paths)
    gh_only = '{"updated_at": "2026-11-24T10:53:23-05:00"}'
    gh_both = '{"first_published": "2026-11-15T09:00:00-05:00", "updated_at": "2026-11-20T09:00:00-05:00"}'
    with conn:
        conn.execute(
            "INSERT INTO jobs (dedupe_key, title, remote, posted_at, description, first_seen_at, "
            "last_seen_at) VALUES ('a', 'Dev', 'unknown', '2026-11-24', '', 't', 't'), "
            "('b', 'Dev', 'unknown', '2026-11-10', '', 't', 't'), "
            "('c', 'Dev', 'unknown', '2026-11-01', '', 't', 't'), "
            "('d', 'Dev', 'unknown', '2026-11-16', '', 't', 't'), "
            "('e', 'Dev', 'unknown', '2026-11-02', '', 't', 't')"
        )
        conn.execute(
            "INSERT INTO job_sources (job_id, source, source_id, scope, url, posted_at, raw, first_seen_at, "
            "last_seen_at) VALUES "
            "(1, 'greenhouse', '1', 'acme', 'https://g/1', '2026-11-24', ?, 't', 't'), "
            "(2, 'greenhouse', '2', 'acme', 'https://g/2', '2026-11-15', ?, 't', 't'), "
            "(2, 'lever', '3', 'acme', 'https://l/3', '2026-11-10', '{}', 't', 't'), "
            "(3, 'lever', '4', 'acme', 'https://l/4', '2026-11-01', '{}', 't', 't'), "
            "(4, 'workable', '5', 'acme', 'https://w/5', '2026-11-16', ?, 't', 't'), "
            "(5, 'greenhouse', '6', 'acme', 'https://g/6', '2026-11-02', ?, 't', 't'), "
            "(5, 'greenhouse', '7', 'acme', 'https://g/7', '2026-11-03', ?, 't', 't')",
            (
                gh_only,
                gh_both,
                '{"published_on": null, "created_at": "2026-11-16T10:00:00Z"}',
                '{"first_published": "", "updated_at": "2026-11-02T09:00:00Z"}',
                '{"first_published": "2026-11-01T09:00:00Z", "updated_at": "2026-11-03T09:00:00Z"}',
            ),
        )
    conn.close()
    monkeypatch.setattr(db, "migrations", lambda: every)
    conn = db.open_db(paths)
    assert [tuple(r) for r in conn.execute("SELECT posted_at, updated_at FROM jobs ORDER BY id")] == [
        (None, "2026-11-24"),
        ("2026-11-10", "2026-11-20"),
        ("2026-11-01", None),
        (None, None),
        ("2026-11-01", "2026-11-03"),
    ]
    assert [r[0] for r in conn.execute("SELECT posted_at FROM job_sources ORDER BY rowid")] == [
        None, "2026-11-15", "2026-11-10", "2026-11-01", None, None, "2026-11-01",
    ]  # fmt: skip
    conn.close()


SALES = "acme|sales manager | milano|milano"  # what a fetch keys "Sales Manager | Milano" at Acme, Milano
OLD = "acme|sviluppatore/a frontend|milano"  # its listing records no location: the key can't be recomputed


@pytest.mark.parametrize(
    ("markets", "keys", "notices"),
    [
        (["it"], ["acme|sviluppatore backend|milano", SALES, "x:1", OLD], {"jobs.merged_titles": 1}),
        (["zz"], None, {}),
    ],
)
def test_dedupe_keys_drop_title_gender_forms(monkeypatch, markets, keys, notices):
    paths = resolve_paths()
    every = db.migrations()
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] < 450])
    conn = db.open_db(paths)
    jobs = [
        ("acme|sviluppatore/a backend|milano", "Sviluppatore/a backend", "Acme"),
        ("acme|sviluppatore backend (m/f)|milano", "Sviluppatore backend (m/f)", "Acme"),
        (SALES, "Sales Manager | Milano", "Acme S.p.A."),
        ("x:1", "Sviluppatore/a", None),
        (OLD, "Sviluppatore/a frontend", "Acme"),
    ]
    with conn:
        write_preference(conn, "markets", markets, "user", None)
        for at, (key, title, company) in enumerate(jobs):
            job_id = conn.execute(
                "INSERT INTO jobs (dedupe_key, title, company, remote, description, first_seen_at, "
                "last_seen_at) VALUES (?, ?, ?, 'unknown', '', ?, ?)",
                (key, title, company, str(at), str(at)),
            ).lastrowid
            conn.execute(
                "INSERT INTO job_sources (job_id, source, source_id, scope, url, raw, fields, first_seen_at, "
                "last_seen_at) VALUES (?, 'x', ?, 'it', 'https://x/1', '{}', ?, 't', 't')",
                (job_id, str(at), "{}" if key == OLD else json.dumps({"location": "Milano, Lombardia"})),
            )
        # The job merged away was applied to and rated: both follow it to the job kept.
        conn.execute(
            "INSERT INTO applications (job_id, title, current_status) VALUES (2, 'Sviluppatore', 'applied')"
        )
        conn.execute(
            "INSERT INTO feedback (job_id, signal, reasons, created_at) VALUES (2, 'down', '[]', 't')"
        )
    conn.close()
    monkeypatch.setattr(db, "migrations", lambda: every)
    conn = db.open_db(paths)
    stored = [r[0] for r in conn.execute("SELECT dedupe_key FROM jobs ORDER BY id")]
    # An unknown market is a pack error: the keys stay as they were.
    assert stored == (keys or [key for key, _, _ in jobs])
    fetched = Job(source="x", source_id="2", url="https://x/2", title="Sales Manager | Milano",
                  company="Acme S.p.A.", location="Milano, Lombardia")  # fmt: skip
    legal, packs = legal_forms(load_packs(["it"])), installed_packs()
    assert dedupe_key(fetched, legal, gender_forms(packs), Gazetteer(packs)) == SALES
    assert db.pop_notices(conn) == notices
    kept = 1 if keys else 2
    for table in ("applications", "feedback"):
        assert [r[0] for r in conn.execute(f"SELECT job_id FROM {table}")] == [kept]
    with conn:
        import_module("wwft.migrations.0450_gender_free_titles").migrate(conn)
    assert [r[0] for r in conn.execute("SELECT dedupe_key FROM jobs ORDER BY id")] == stored
    conn.close()


def test_stored_pay_gets_a_period_unknown_for_adzuna_and_yearly_otherwise(monkeypatch):
    paths = resolve_paths()
    every = db.migrations()
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] <= 452])
    conn = db.open_db(paths)
    with conn:
        conn.execute(
            "INSERT INTO jobs (dedupe_key, title, remote, salary_min, description, first_seen_at, "
            "last_seen_at) VALUES ('a', 'Dev', 'unknown', 25000, '', 't', 't'), "
            "('b', 'Dev', 'unknown', 40000, '', 't', 't')"
        )
        conn.execute(
            "INSERT INTO job_sources (job_id, source, source_id, scope, url, raw, first_seen_at, "
            "last_seen_at, fields) VALUES "
            "(1, 'adzuna', '1', 'it', 'https://a/1', '{}', 't', 't', '{\"salary_min\": 25000}'), "
            "(2, 'lever', '2', 'prima', 'https://l/2', '{}', 't', 't', '{\"salary_min\": 40000}')"
        )
    conn.close()
    monkeypatch.setattr(db, "migrations", lambda: every)
    conn = db.open_db(paths)
    assert [r[0] for r in conn.execute("SELECT pay_period FROM jobs ORDER BY id")] == ["unknown", "year"]
    fields = conn.execute("SELECT fields FROM job_sources ORDER BY id")
    assert [json.loads(r["fields"])["pay_period"] for r in fields] == ["unknown", "year"]
    conn.close()
