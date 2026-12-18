import json
import sqlite3
from contextlib import closing

import pytest

from wwft import config, settings
from wwft.jobs import phrase_work_mode, save_listings
from wwft.settings import (
    NOT_SET,
    REDACTED,
    SET,
    SettingError,
    active_packs,
    current,
    keys_configured,
    mark_setup_complete,
    parse_text,
    preference_rows,
    set_setting,
    setup_complete,
    stored_value,
    undo_change,
    unknown_fields,
    unreported_changes,
    work_mode_phrases,
    write_preference,
)
from wwft.sources import Job
from wwft.sources.adzuna import Adzuna


@pytest.mark.parametrize(
    ("name", "text", "value"),
    [
        ("role_families", "backend, platform", ["backend", "platform"]),
        ("locations", "Milan, Turin", ["Milan", "Turin"]),
        ("remote", " hybrid ", "hybrid"),
        ("salary_floor", "60000 eur", {"amount": 60000, "currency": "EUR"}),
        (
            "spoken_languages",
            "it native, EN:C1",
            [{"language": "it", "level": "native"}, {"language": "en", "level": "C1"}],
        ),
        ("markets", "it", ["it"]),
        ("sources.disabled", "remotive", ["remotive"]),
        ("sources.disabled", "adzuna:it, remotive:remote", ["adzuna:it", "remotive:remote"]),
        ("sources.enabled", "lever", ["lever"]),
        ("sources.rate_limits", "adzuna=30, lever=0.5", {"adzuna": 30.0, "lever": 0.5}),
        (
            "work_mode.phrases",
            "remote: full remote, da remoto; hybrid: ibrido",
            {"remote": ["full remote", "da remoto"], "hybrid": ["ibrido"]}
            | dict.fromkeys(("partial_remote", "count_words", "day_words", "out_of", "share_words"), []),
        ),
        ("sources.companies", "lever:acme", ["lever:acme"]),
        ("driving_licence", "yes", True),
        ("part_time_floor", "24000 eur", {"amount": 24000, "currency": "EUR"}),
        ("salary.floor_tolerance_pct", "5", 5.0),
        ("applications.reapply_after_days", "90", 90),
        (
            "ranking.weights.onsite",
            "skill=40, seniority=15, location=25, language=10, salary=10",
            {"skill": 40, "seniority": 15, "location": 25, "language": 10, "salary": 10},
        ),
    ],
)
def test_parse_and_store_each_preference(store, name, text, value):
    assert set_setting(store, name, parse_text(name, text), "user").value == value
    assert current(store.conn, name) == value
    assert preference_rows(store.conn)[name] == {"value": value, "source": "user"}


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        ("salary_floor", "lots", "amount and currency"),
        ("spoken_languages", "italian", "language and level"),
        ("spoken_languages", "klingon C1", "unknown language 'klingon'"),
        ("spoken_languages", "it fluent", "invalid value for spoken_languages"),
        ("remote", "sometimes", "invalid value for remote"),
        ("role_families", "astronaut", "unknown role_families"),
        ("excluded_families", "astronaut", "unknown excluded_families"),
        ("sources.disabled", "nope", "unknown sources.disabled"),
        ("sources.disabled", "adzuna:jp", "adzuna does not cover 'jp'; it covers: it, de"),
        ("sources.disabled", "lever:it", "lever does not cover 'it'; it covers: none"),
        ("sources.enabled", "nope", "unknown sources.enabled"),
        ("sources.rate_limits", "adzuna=fast", "source=calls per minute"),
        ("sources.rate_limits", "nope=3", "unknown sources.rate_limits"),
        ("sources.rate_limits", "adzuna=0", "invalid value for sources.rate_limits"),
        ("work_mode.phrases", "full remote", "partial_remote: smart working"),
        ("ranking.weights.remote", "skill=most", "weights in percent"),
        (
            "ranking.weights.remote",
            "skill=101, seniority=20, location=15, language=10, salary=5",
            "invalid value for ranking.weights.remote",
        ),
        (
            "ranking.weights.remote",
            "skill=50, seniority=20, location=15, language=10, salary=5, bogus=9",
            "invalid value for ranking.weights.remote",
        ),
        ("protected_category", "maybe", "invalid value for protected_category"),
        ("sources.companies", "ashby:acme", "unknown sources.companies"),
        ("sources.companies", "acme", "invalid value for sources.companies"),
        ("nope", "x", "unknown setting"),
        ("markets", " , ", "markets needs at least one country pack, e.g. it"),
        ("verify.top_n", "many", r"write verify.top_n as a number, e.g. 5$"),
        ("sources.max_wait_seconds", "soon", r"write sources.max_wait_seconds as a number, e.g. 5.0$"),
    ],
)
def test_invalid_values_are_refused(store, name, text, message):
    with pytest.raises(SettingError, match=message):
        set_setting(store, name, parse_text(name, text), "user")


def test_unknown_market_is_refused_with_what_is_installed(store):
    with pytest.raises(SettingError, match="no market pack 'zz' is installed; installed: it.$"):
        set_setting(store, "markets", ["zz"], "user")
    with pytest.raises(SettingError, match="set remote to anything but onsite"):
        set_setting(store, "markets", ["it", "remote"], "user")


def test_every_change_is_logged_and_unknown_clears(store):
    set_setting(store, "remote", "remote", "resume", ["Fully remote"])
    set_setting(store, "remote", "hybrid", "user")
    set_setting(store, "remote", parse_text("remote", "unknown"), "user")
    log = store.conn.execute(
        "SELECT old_value, new_value, source FROM preference_changes ORDER BY id"
    ).fetchall()
    assert [tuple(r) for r in log] == [
        (None, '"remote"', "resume"),
        ('"remote"', '"hybrid"', "user"),
        ('"hybrid"', None, "user"),
    ]
    assert "remote" in unknown_fields(store.conn)


def test_resume_values_keep_their_evidence(store):
    set_setting(store, "locations", ["Milano"], "resume", ["Sede: Milano"])
    row = store.conn.execute("SELECT source, evidence FROM preferences WHERE field = 'locations'").fetchone()
    assert (row["source"], json.loads(row["evidence"])) == ("resume", ["Sede: Milano"])


def test_keys_go_to_config_and_are_redacted_in_the_log(store):
    assert keys_configured(store.paths) == {
        "sources.adzuna.app_id": False, "sources.adzuna.app_key": False, "sources.jooble.key": False,
    }  # fmt: skip
    set_setting(store, "sources.adzuna.app_key", "test-key", "user")
    set_setting(store, "sources.adzuna.app_key", None, "user")
    set_setting(store, "sources.adzuna.app_key", "other-key", "user")
    assert config.get_key(store.paths, "adzuna", "app_key") == "other-key"
    log = [
        tuple(r)
        for r in store.conn.execute("SELECT old_value, new_value FROM preference_changes ORDER BY id")
    ]
    assert log == [(None, REDACTED), (REDACTED, None), (None, REDACTED)]
    assert "other-key" not in store.paths.db_file.read_bytes().decode("latin-1")
    assert keys_configured(store.paths)["sources.adzuna.app_key"]


def test_setup_flag(store):
    assert not setup_complete(store.conn)
    mark_setup_complete(store.conn)
    assert setup_complete(store.conn)


def test_spoken_languages_accept_names_and_native_wording(store):
    text = "it native, english native, Tedesco mother tongue, fr b2"
    assert set_setting(store, "spoken_languages", parse_text("spoken_languages", text), "user").value == [
        {"language": "it", "level": "native"},
        {"language": "en", "level": "native"},
        {"language": "de", "level": "native"},
        {"language": "fr", "level": "B2"},
    ]


def test_markets_start_unknown(store):
    assert current(store.conn, "markets") is None
    assert "markets" in unknown_fields(store.conn)


def test_flat_names_are_aliases_of_the_dotted_ones(store):
    assert set_setting(store, "enabled_sources", ["lever"], "user").value == ["lever"]
    assert current(store.conn, "sources.enabled") == current(store.conn, "enabled_sources") == ["lever"]
    assert "enabled_sources" not in preference_rows(store.conn)


def test_undo_restores_the_replaced_value_and_is_logged(store):
    set_setting(store, "remote", "hybrid", "user")
    change = set_setting(store, "remote", "remote", "user")
    with pytest.raises(SettingError, match="remote has changed since change 1: undo change 2 first"):
        undo_change(store, 1)
    undone = undo_change(store, change.change_id)
    assert (undone.field, undone.value, current(store.conn, "remote")) == ("remote", "hybrid", "hybrid")
    log = store.conn.execute("SELECT id, source, undone FROM preference_changes ORDER BY id").fetchall()
    assert [tuple(row) for row in log] == [(1, "user", 0), (2, "user", 1), (3, "undo", 0)]
    with pytest.raises(SettingError, match="already undone"):
        undo_change(store, change.change_id)
    undo_change(store, undone.change_id)
    assert current(store.conn, "remote") == "remote"


def test_undo_holds_the_write_lock_from_its_check_to_its_write(store, monkeypatch):
    set_setting(store, "remote", "hybrid", "user")
    change = set_setting(store, "remote", "remote", "user")
    blocked = []

    def checked_while_another_process_writes(conn, field):
        if not blocked:
            with (
                closing(sqlite3.connect(store.paths.db_file, timeout=0)) as other,
                pytest.raises(sqlite3.OperationalError, match="locked"),
            ):
                other.execute("UPDATE preferences SET value = '\"onsite\"' WHERE field = 'remote'")
            blocked.append(field)
        return stored_value(conn, field)

    monkeypatch.setattr(settings, "stored_value", checked_while_another_process_writes)
    undo_change(store, change.change_id)
    assert (blocked, current(store.conn, "remote")) == (["remote"], "hybrid")


def test_undo_to_unknown_and_what_cannot_be_undone(store):
    first = set_setting(store, "locations", ["Milano"], "user")
    assert undo_change(store, first.change_id).value is None
    assert "locations" in unknown_fields(store.conn)
    key = set_setting(store, "sources.adzuna.app_key", "test-key", "user")
    with pytest.raises(SettingError, match="set the key again"):
        undo_change(store, key.change_id)
    with pytest.raises(SettingError, match="no change 99"):
        undo_change(store, 99)


def test_changes_nobody_saw_are_reported_once(store):
    set_setting(store, "remote", "remote", "user")
    with store.conn:
        write_preference(store.conn, "markets", ["it"], "migration", ["Torino"])
    (reported,) = unreported_changes(store.conn)
    assert reported | {"change_id": 0} == {
        "change_id": 0, "field": "markets", "before": None, "after": ["it"], "source": "migration",
        "undo": f"undo_change {reported['change_id']}",
    }  # fmt: skip
    assert unreported_changes(store.conn) == []
    with store.conn:
        unseen = write_preference(store.conn, "markets", ["it", "de"], "migration", None)
    undo_change(store, unseen)
    assert unreported_changes(store.conn) == []  # undone before anyone saw it


def test_a_phrase_with_no_words_would_match_everything(store):
    with pytest.raises(SettingError, match="no letters or digits"):
        set_setting(store, "work_mode.phrases", {"remote": ["-"], "hybrid": []}, "user")


def test_changing_work_mode_phrases_retags_stored_jobs(in_italy):
    store = in_italy
    texts = [
        "Ruolo ibrido a Milano",
        "Lavoro full remote",
        "Sede a Torino",
        "Ibrido, ma l'annuncio dice onsite",
    ]
    keyed = [
        (str(n), Job(source="adzuna", source_id=str(n), url="https://a.example/", title="Dev",
                     description=text, remote="onsite" if n == 3 else "unknown"))
        for n, text in enumerate(texts)
    ]  # fmt: skip
    save_listings(store.conn, Adzuna.info, keyed, "it", "2026-12-04T00:00:00+00:00")
    first = set_setting(store, "work_mode.phrases", {"remote": ["full remote"], "hybrid": ["ibrido"]}, "user")
    assert first.effect == {"retagged": {"hybrid": 1, "remote": 1}}
    second = set_setting(
        store, "work_mode.phrases", {"remote": ["ibrido", "full remote"], "hybrid": []}, "user"
    )
    assert second.effect == {"retagged": {"remote": 1}}
    assert undo_change(store, second.change_id).effect == {"retagged": {"hybrid": 1}}
    stated = store.conn.execute("SELECT remote, remote_evidence FROM jobs WHERE dedupe_key = '3'").fetchone()
    assert tuple(stated) == ("onsite", None)


def test_the_packs_phrases_carry_the_share_rule(in_italy):
    phrases = work_mode_phrases(in_italy.conn, active_packs(in_italy.conn))
    assert phrase_work_mode("Dev", "Smart working 2 giorni", phrases)[0] == "hybrid"


def test_protected_category_is_kept_for_undo_but_shown_only_as_set_or_not(store):
    assert preference_rows(store.conn)["protected_category"] == {"value": NOT_SET, "source": "default"}
    assert "protected_category" not in unknown_fields(store.conn)  # optional: setup never asks for it
    change = set_setting(store, "protected_category", "yes", "user")
    assert change.value == SET
    assert current(store.conn, "protected_category") == "yes"
    assert preference_rows(store.conn)["protected_category"] == {"value": SET, "source": "user"}
    assert undo_change(store, change.change_id).value == NOT_SET
    log = store.conn.execute("SELECT old_value, new_value FROM preference_changes ORDER BY id").fetchall()
    assert [tuple(row) for row in log] == [(None, '"yes"'), ('"yes"', None)]


def test_a_sensitive_change_nobody_saw_is_reported_only_as_set(store):
    with store.conn:
        write_preference(store.conn, "protected_category", "no", "migration", None)
    (reported,) = unreported_changes(store.conn)
    assert (reported["before"], reported["after"]) == (NOT_SET, SET)
