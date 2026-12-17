import json
import subprocess
import sys
from dataclasses import replace
from importlib.metadata import EntryPoint
from types import SimpleNamespace

import pytest
from mcp import Client
from support.fake_source import FakeSource, register_sources
from support.market_pack import BUILT_IN, TESTLAND, register_packs
from test_server import call

from wwft import cli, markets
from wwft.contracts import SearchFilters
from wwft.packs import GROUP, PackError
from wwft.search import search_jobs
from wwft.server import build_server
from wwft.settings import current, mark_setup_complete, open_store, set_setting
from wwft.sources import Country, Job


def test_installed_packs_show_whether_they_are_active(store):
    assert markets.list_markets(store.conn) == {
        "installed": [{"id": "it", "name": "Italy", "country": "IT", "active": False}],
        "available": [],
    }
    set_setting(store, "markets", ["it"], "user")
    assert markets.list_markets(store.conn)["installed"][0]["active"] is True


def test_official_packs_not_installed_are_offered_with_the_cli_line(store, monkeypatch):
    monkeypatch.setattr(markets, "OFFICIAL", ("it", "de"))
    assert markets.list_markets(store.conn)["available"] == [{"id": "de", "install": "wwft market add de"}]


@pytest.mark.parametrize(
    ("source", "installed"),
    [
        ("de", "wwft-market-de"),
        ("https://github.com/someone/wwft-market-de", "git+https://github.com/someone/wwft-market-de"),
        (
            "https://github.com/someone/wwft-market-de@v1.2",
            "git+https://github.com/someone/wwft-market-de@v1.2",
        ),
        ("git+https://github.com/someone/pack@main", "git+https://github.com/someone/pack@main"),
        ("git+ssh://git@github.com/someone/pack", "git+ssh://git@github.com/someone/pack"),
    ],
)
def test_a_pack_id_or_its_repository_is_what_gets_installed(source, installed):
    assert markets.requirement(source) == installed


@pytest.mark.parametrize(
    "source", ["--index-url=http://evil", "de; rm", "DE", "../it", "http://example.com/p"]
)
def test_anything_else_never_reaches_the_installer(source):
    with pytest.raises(PackError, match="is neither a market pack id"):
        markets.requirement(source)


@pytest.fixture
def installer(monkeypatch):
    """Runs nothing; records each command and installs `installs` into the entry points it shows."""
    ran: list[list[str]] = []
    state = SimpleNamespace(entries=[BUILT_IN], installs=[])

    def run(command, check):
        ran.append(command)
        state.entries += state.installs
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(markets.subprocess, "run", run)
    monkeypatch.setattr(markets.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        markets, "entry_points", lambda group, name=None: [e for e in state.entries if name in (None, e.name)]
    )
    return SimpleNamespace(ran=ran, state=state)


def _installed(name, dist):
    found = SimpleNamespace(name=dist, version="1")
    return SimpleNamespace(name=name, value=f"{dist}:pack", module=dist, dist=found)


def test_uv_installs_into_wwfts_own_environment_when_present(installer, monkeypatch):
    monkeypatch.setattr(markets.shutil, "which", lambda name: "/bin/uv")
    markets.add("de")
    assert installer.ran == [["/bin/uv", "pip", "install", "--python", sys.executable, "wwft-market-de"]]


def test_add_reports_the_packs_the_install_registered(installer, capsys):
    installer.state.installs = [_installed("de", "wwft-market-de"), _installed("at", "wwft-market-de")]
    assert cli.main(["market", "add", "https://github.com/someone/wwft-market-de"]) == 0
    assert installer.ran == [
        [sys.executable, "-m", "pip", "install", "git+https://github.com/someone/wwft-market-de"]
    ]
    out = capsys.readouterr().out
    assert "market packs added: at, de." in out and "restart a running wwft server" in out


def test_add_says_when_the_package_is_no_market_pack(installer, capsys):
    assert cli.main(["market", "add", "de"]) == 0
    assert "not a wwft market pack" in capsys.readouterr().out


def test_remove_uninstalls_the_distribution_that_registers_the_id(installer, capsys):
    installer.state.entries.append(_installed("de", "acme-packs"))
    assert cli.main(["market", "remove", "de"]) == 0
    assert installer.ran == [[sys.executable, "-m", "pip", "uninstall", "-y", "acme-packs"]]
    assert capsys.readouterr().out == ""


def _set_markets(markets):
    with open_store() as store:  # raw: de is installed only in the installer's entry points
        store.conn.execute("UPDATE preferences SET value = ? WHERE field = 'markets'", (json.dumps(markets),))
        store.conn.commit()


def test_removing_an_active_market_takes_it_out_of_your_markets_in_a_logged_change(installer, capsys):
    installer.state.entries.append(_installed("de", "wwft-market-de"))
    cli.main(["set", "markets", "it"])
    _set_markets(["it", "de"])
    capsys.readouterr()
    assert cli.main(["market", "remove", "de"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "de taken out of your markets:",
        "markets = it  (change 2; `wwft undo 2` reverts it)",
    ]
    with open_store() as store:
        assert current(store.conn, "markets") == ["it"]


def test_your_last_market_is_never_removed(installer, capsys):
    installer.state.entries.append(_installed("de", "wwft-market-de"))
    cli.main(["set", "markets", "it"])
    _set_markets(["de"])
    assert cli.main(["market", "remove", "de"]) == 1
    assert "de is your only market" in capsys.readouterr().err
    assert installer.ran == []


@pytest.mark.parametrize(
    ("market", "why"), [("it", "it is built in until 0.2"), ("de", "no market pack 'de' is installed")]
)
def test_a_built_in_or_missing_pack_is_not_removed(installer, capsys, market, why):
    assert cli.main(["market", "remove", market]) == 1
    assert why in capsys.readouterr().err
    assert installer.ran == []


def test_cli_market_list(capsys, monkeypatch):
    monkeypatch.setattr(markets, "OFFICIAL", ("it", "de"))
    cli.main(["set", "markets", "it"])
    capsys.readouterr()
    assert cli.main(["market", "list"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "it  Italy (IT)  active",
        "de  not installed: wwft market add de",
    ]


async def test_list_and_set_markets_from_the_chat(store):
    mark_setup_complete(store.conn)
    async with Client(build_server()) as client:
        error, body = await call(client, "set_markets", {"markets": ["it"]})
        assert not error and (body["field"], body["value"]) == ("markets", ["it"])
        error, body = await call(client, "list_markets")
        assert not error and body["installed"][0]["active"] is True
        error, body = await call(client, "set_markets", {"markets": ["de"]})
        assert error and "no market pack 'de' is installed" in body
    with open_store() as store:
        assert current(store.conn, "markets") == ["it"]


class _CountrySource(FakeSource):
    info = replace(FakeSource.info, countries={"it": Country("EUR"), "zz": Country("EUR")})

    async def search(self, query):
        return [{"id": query.country, "where": {"it": "Milano", "zz": "Testville"}[query.country or ""]}]

    def normalise(self, raw, ctx):
        return Job(
            source="fake",
            source_id=raw["id"],
            url=f"https://fake.example/jobs/{raw['id']}",
            title="Backend Engineer",
            location=raw["where"],
            country=ctx.country,
            remote="onsite",
        )


@pytest.fixture
def two_markets(ready, monkeypatch):
    register_packs(monkeypatch, TESTLAND)
    register_sources(monkeypatch, ("fake", f"{__name__}:_CountrySource"))
    for name, value in {"sources.enabled": ["fake"], "locations": ["Milano", "Testville"]}.items():
        set_setting(ready, name, value, "user")
    return ready


@pytest.mark.parametrize(
    ("active", "found"),
    [(["it", "zz"], {("Milano", "it"), ("Testville", "zz")}), (["zz"], {("Testville", "zz")})],
)
async def test_markets_merge_into_one_list_and_none_is_hard_wired(two_markets, active, found):
    set_setting(two_markets, "markets", active, "user")
    result = await search_jobs(two_markets, SearchFilters(sources=["fake"]))
    assert {(job["location"], job["country"]) for job in result["jobs"]} == found


def test_the_built_in_pack_is_registered_like_any_other():
    assert EntryPoint("it", "wwft.packs.it:pack", GROUP) in markets.entry_points(group=GROUP, name="it")
