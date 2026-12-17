"""A second market pack, and installing packs by hand for tests."""

from importlib.metadata import EntryPoint

import pytest

import wwft.markets as markets
import wwft.packs as packs

BUILT_IN = EntryPoint("it", "wwft.packs.it:pack", packs.GROUP)
TESTLAND = EntryPoint("zz", "support.market_pack:pack", packs.GROUP)


def pack():
    return {
        "id": "zz",
        "version": 1,
        "name": "Testland",
        "country": "ZZ",
        "country_names": ["Testland"],
        "locales": ["en"],
        "role_families": [
            {
                "id": "backend",
                "name": "Backend",
                "description": "Servers.",
                "synonyms": {"en": ["backend engineer"]},
            }
        ],
        "places": [{"name": "Testville"}],
    }


def register_packs(monkeypatch: pytest.MonkeyPatch, *extra: EntryPoint) -> None:
    """Make the built-in it and `extra` the only installed market packs."""
    installed = (*extra, BUILT_IN)

    def found(group: str, name: str | None = None) -> list[EntryPoint]:
        return [entry for entry in installed if name in (None, entry.name)]

    monkeypatch.setattr(packs, "entry_points", found)
    monkeypatch.setattr(markets, "entry_points", found)
