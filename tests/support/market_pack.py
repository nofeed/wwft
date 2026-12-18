"""A second market pack, and choosing the installed packs for tests."""

from importlib.metadata import EntryPoint, EntryPoints
from types import SimpleNamespace

import pytest

import wwft.packs as packs

IT = EntryPoint("it", "wwft_market_it:pack", packs.GROUP)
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


def dist(package: str, *entries: EntryPoint, api: str | None = ">=1.0,<2") -> SimpleNamespace:
    """A distribution registering `entries`, each declaring the market API range `api` (None: none)."""
    ranges = [EntryPoint(entry.name, api, packs.API_GROUP) for entry in entries if api is not None]
    return SimpleNamespace(name=package, version="1", entry_points=EntryPoints([*entries, *ranges]))


def register_packs(monkeypatch: pytest.MonkeyPatch, *extra: EntryPoint, api: str | None = ">=1.0,<2") -> None:
    """Make wwft-market-it and `extra`, each its own package declaring `api`, the only installed packs."""
    installed = [dist("wwft-market-it", IT), *(dist(entry.module, entry, api=api) for entry in extra)]
    monkeypatch.setattr(packs, "distributions", lambda: installed)
