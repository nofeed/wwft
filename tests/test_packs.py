from importlib.metadata import EntryPoint

import pytest

import wwft.packs as packs
from wwft.packs import PackError, load_pack

PLUGIN = {
    "id": "it",
    "version": 1,
    "name": "Italy extras",
    "country": "IT",
    "locales": ["it", "de"],
    "role_families": [
        {
            "id": "backend",
            "name": "x",
            "description": "x",
            "synonyms": {"it": ["sviluppatore backend", "backendista"]},
        },
        {
            "id": "gamedev",
            "name": "Game development",
            "description": "Games.",
            "synonyms": {"en": ["game developer"]},
        },
    ],
}


def plugin_pack():
    return PLUGIN


def _entry_points(monkeypatch, *extra):
    builtin = EntryPoint("it", "wwft.packs:italy", packs.GROUP)
    monkeypatch.setattr(
        packs, "entry_points", lambda group, name: [e for e in extra + (builtin,) if e.name == name]
    )


def test_italy_is_the_default_pack():
    pack = load_pack(packs.DEFAULT_MARKET)
    assert pack.country == "IT"
    assert len(pack.role_families) >= 13
    assert "backend" in pack.family_ids()


def test_plugins_extend_a_pack_without_removing_anything(monkeypatch):
    _entry_points(monkeypatch, EntryPoint("it", "test_packs:plugin_pack", packs.GROUP))
    pack = load_pack("it")
    backend = next(f for f in pack.role_families if f.id == "backend")
    assert backend.name == "Backend"
    assert backend.synonyms["it"].count("sviluppatore backend") == 1
    assert "backendista" in backend.synonyms["it"]
    assert pack.family_ids()[-1] == "gamedev"
    assert pack.locales == ["en", "it", "de"]


def test_a_plugin_must_return_the_pack_it_registers(monkeypatch):
    _entry_points(
        monkeypatch,
        EntryPoint("it", "wwft.packs:italy", packs.GROUP),
        EntryPoint("de", "wwft.packs:italy", packs.GROUP),
    )
    with pytest.raises(PackError, match="returns pack 'it'"):
        load_pack("de")


def test_missing_pack():
    with pytest.raises(PackError, match="no market pack 'zz'"):
        load_pack("zz")
