import json

import pytest

from wwft import config
from wwft.settings import (
    REDACTED,
    SettingError,
    current,
    keys_configured,
    mark_setup_complete,
    parse_text,
    preference_rows,
    set_setting,
    setup_complete,
    unknown_fields,
)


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
        ("deal_breakers", "gambling, defence", ["gambling", "defence"]),
        ("markets", "it", ["it"]),
        ("disabled_sources", "remotive", ["remotive"]),
        ("disabled_sources", "adzuna:it, remotive:remote", ["adzuna:it", "remotive:remote"]),
        ("enabled_sources", "lever", ["lever"]),
        ("rate_limits", "adzuna=30, lever=0.5", {"adzuna": 30.0, "lever": 0.5}),
        (
            "work_mode_phrases",
            "remote: full remote, da remoto; hybrid: ibrido",
            {"remote": ["full remote", "da remoto"], "hybrid": ["ibrido"]},
        ),
        ("companies", "lever:acme", ["lever:acme"]),
    ],
)
def test_parse_and_store_each_preference(store, name, text, value):
    assert set_setting(store, name, parse_text(name, text), "user") == value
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
        ("disabled_sources", "nope", "unknown disabled_sources"),
        ("disabled_sources", "adzuna:jp", "adzuna does not cover 'jp'; it covers: it, de"),
        ("disabled_sources", "lever:it", "lever does not cover 'it'; it covers: none"),
        ("enabled_sources", "nope", "unknown enabled_sources"),
        ("rate_limits", "adzuna=fast", "source=calls per minute"),
        ("rate_limits", "nope=3", "unknown rate_limits"),
        ("rate_limits", "adzuna=0", "invalid value for rate_limits"),
        ("work_mode_phrases", "full remote", "phrases per work mode"),
        ("companies", "workable:acme", "unknown companies"),
        ("companies", "acme", "invalid value for companies"),
        ("nope", "x", "unknown setting"),
    ],
)
def test_invalid_values_are_refused(store, name, text, message):
    with pytest.raises(SettingError, match=message):
        set_setting(store, name, parse_text(name, text), "user")


def test_unknown_market_is_refused_with_what_is_installed(store):
    with pytest.raises(SettingError, match="no market pack 'zz' is installed; installed: it.$"):
        set_setting(store, "markets", ["zz"], "user")
    with pytest.raises(SettingError, match="set remote to remote or any"):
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
    assert keys_configured(store.paths) == {"sources.adzuna.app_id": False, "sources.adzuna.app_key": False}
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
    assert set_setting(store, "spoken_languages", parse_text("spoken_languages", text), "user") == [
        {"language": "it", "level": "native"},
        {"language": "en", "level": "native"},
        {"language": "de", "level": "native"},
        {"language": "fr", "level": "B2"},
    ]


def test_markets_start_unknown(store):
    assert current(store.conn, "markets") is None
    assert "markets" in unknown_fields(store.conn)
