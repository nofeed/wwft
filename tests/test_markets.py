import subprocess
import sys
from dataclasses import replace
from importlib.metadata import EntryPoint, entry_points, version
from types import SimpleNamespace

import pytest
from mcp import Client
from support.fake_source import FakeSource, register_sources
from support.market_pack import IT, TESTLAND, dist, register_packs
from test_server import call

from wwft import cli, markets, packs, plugins
from wwft.contracts import SearchFilters
from wwft.packs import GROUP, PackError
from wwft.search import search_jobs
from wwft.server import build_server
from wwft.settings import current, open_store, set_setting
from wwft.sources import GROUP as SOURCES
from wwft.sources import Country, Job
from wwft.sources import packages as source_packages


def test_installed_packs_show_whether_they_are_active(store):
    assert markets.list_markets(store.conn) == {
        "installed": [{"id": "it", "name": "Italy", "country": "IT", "active": False}],
        "available": [],
    }
    set_setting(store, "markets", ["it"], "user")
    assert markets.list_markets(store.conn)["installed"][0]["active"] is True


def test_official_packs_not_installed_are_offered_with_the_cli_line(store, monkeypatch):
    monkeypatch.setattr(
        markets,
        "MARKETS",
        replace(markets.MARKETS, official={"it": "https://x.example/it", "de": "https://x.example/de"}),
    )
    assert markets.list_markets(store.conn)["available"] == [{"id": "de", "install": "wwft market add de"}]


@pytest.mark.parametrize(
    ("target", "why"),
    [
        ("test_packs:broken_pack", "market pack test_packs:broken_pack is invalid"),
        ("no_such_module:pack", "does not load: ModuleNotFoundError"),
        ("test_packs:no_such_function", "does not load: AttributeError"),
        ("test_packs:PLUGIN", "does not load: TypeError"),
    ],
)
def test_a_broken_pack_is_listed_with_its_reason(store, monkeypatch, target, why):
    register_packs(monkeypatch, EntryPoint("zz", target, GROUP))
    installed = markets.list_markets(store.conn)["installed"]
    assert [pack["id"] for pack in installed] == ["it", "zz"]
    assert why in installed[1]["broken"]


def test_a_pack_outside_the_market_api_is_listed_as_broken(store, monkeypatch):
    register_packs(monkeypatch, EntryPoint("zz", "no_such_module:pack", GROUP), api=">=2.0,<3")
    assert markets.list_markets(store.conn)["installed"][1] == {
        "id": "zz",
        "active": False,
        "broken": "market pack no_such_module needs market API >=2.0,<3, wwft has 1.1; update wwft",
    }


async def test_with_no_pack_installed_wwft_starts_and_says_which_to_add(monkeypatch, resume_file):
    monkeypatch.setattr(packs, "distributions", list)
    none = "no market installed: wwft market add it"
    async with Client(build_server()) as client:
        error, body = await call(client, "list_markets")
        assert not error and body == {
            "installed": [],
            "available": [{"id": "it", "install": "wwft market add it"}],
        }
        error, body = await call(client, "setup", {"resume": str(resume_file("minimal", "md")), "claims": []})
        assert not error
        error, body = await call(client, "set_markets", {"markets": ["it"]})
        assert error and none in body
        error, body = await call(client, "search_jobs")
        assert error and none in body


@pytest.mark.parametrize(
    ("repository", "installed"),
    [
        ("https://github.com/someone/wwft-market-de", "git+https://github.com/someone/wwft-market-de"),
        (
            "https://github.com/someone/wwft-market-de@v1.2",
            "git+https://github.com/someone/wwft-market-de@v1.2",
        ),
        ("git+https://github.com/someone/pack@main", "git+https://github.com/someone/pack@main"),
        ("git+ssh://git@github.com/someone/pack", "git+ssh://git@github.com/someone/pack"),
        (
            "https://token@git.example.org:8443/team/pack@v2",
            "git+https://token@git.example.org:8443/team/pack@v2",
        ),
    ],
)
def test_a_git_repository_is_what_gets_installed(repository, installed):
    assert plugins.requirement(repository)[0] == installed


@pytest.mark.parametrize(
    "repository",
    [
        "de", "wwft-market-de", "--index-url=http://evil", "../it", "http://example.com/p", "https://",
        "https://github.com", "https://-evil/p", "https://github.com/a b", "ssh://git@github.com/p",
        "xhttps://github.com/p", "git+https://github.com/p\n--pre", "git@github.com:someone/pack",
        "git+ssh://git@github.com:someone/pack", "git+ssh://-oProxyCommand=x@github.com/p",
        "https://github.com/a/b@--upload-pack=x", "https://github.com/a/b#egg=x", "https://github.com/a/b?x=1",
        "https://gïthub.com/a/b", "https://github.com/a/b@",
    ],
)  # fmt: skip
def test_anything_but_a_git_repository_never_reaches_the_installer(repository):
    with pytest.raises(PackError, match="is not a git repository"):
        plugins.requirement(repository)


def _dist(package, *ids):
    return dist(package, *(EntryPoint(market, f"{package.replace('-', '_')}:pack", GROUP) for market in ids))


@pytest.fixture
def installer(monkeypatch):
    """Runs nothing; records each command, and an install adds `installs` to the installed distributions."""
    ran: list[list[str]] = []
    state = SimpleNamespace(dists=[dist("wwft-market-it", IT)], installs=[])

    def run(command, check):
        ran.append(command)
        state.dists += state.installs
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(plugins.subprocess, "run", run)
    monkeypatch.setattr(plugins.shutil, "which", lambda name: None)
    monkeypatch.setattr(packs, "distributions", lambda: state.dists)
    return SimpleNamespace(ran=ran, state=state)


REPO = "https://github.com/someone/wwft-market-de"
PINNED = f"wwft=={version('wwft')}"


def test_uv_installs_into_wwfts_own_environment_and_never_moves_wwft(installer, monkeypatch):
    monkeypatch.setattr(plugins.shutil, "which", lambda name: "/bin/uv")
    plugins.add(markets.MARKETS, REPO)
    assert installer.ran == [["/bin/uv", "pip", "install", "--python", sys.executable, f"git+{REPO}", PINNED]]


def test_add_reports_the_packs_the_install_registered(installer, capsys):
    installer.state.installs = [_dist("wwft-market-de", "de", "at")]
    assert cli.main(["market", "add", REPO]) == 0
    assert installer.ran == [[sys.executable, "-m", "pip", "install", f"git+{REPO}", PINNED]]
    out = capsys.readouterr().out
    assert "market packs added: at, de." in out and "restart a running wwft server" in out


def test_add_says_when_the_package_is_no_market_pack(installer, capsys):
    installer.state.installs = [_dist("requests")]
    assert cli.main(["market", "add", REPO]) == 0
    assert "not a wwft market pack" in capsys.readouterr().out


def test_remove_uninstalls_the_distribution_that_registers_the_id(installer, capsys):
    installer.state.dists.append(_dist("acme-packs", "de"))
    assert cli.main(["market", "remove", "de"]) == 0
    assert installer.ran == [[sys.executable, "-m", "pip", "uninstall", "-y", "acme-packs"]]
    assert capsys.readouterr().out == ""


def test_a_pack_any_markets_setting_names_is_not_removed(installer, capsys):
    installer.state.dists.append(_dist("wwft-market-dach", "de", "at"))
    with open_store() as store:  # raw rows: de and at are installed only in the installer's distributions
        store.conn.executemany(
            "INSERT INTO preferences (field, value, source, updated_at) VALUES (?, ?, 'user', 'x')",
            [
                ("markets", '["it", "at"]'),
                ("profile:dach/markets", '["de", "at"]'),
                ("search:x/markets", None),
            ],
        )
        store.conn.commit()
    assert cli.main(["market", "remove", "de"]) == 1
    assert capsys.readouterr().err.strip() == (
        "wwft: at (global); de, at (profile:dach) still in your markets: take them out with set_markets first"
    )
    assert installer.ran == []


def test_a_missing_pack_is_not_removed(installer, capsys):
    assert cli.main(["market", "remove", "de"]) == 1
    assert "no market pack 'de' is installed" in capsys.readouterr().err
    assert installer.ran == []


def test_removing_it_uninstalls_every_package_that_registers_it(installer):
    installer.state.dists.append(_dist("acme-italy", "it"))  # extends wwft-market-it
    assert cli.main(["market", "remove", "it"]) == 0
    assert installer.ran == [[sys.executable, "-m", "pip", "uninstall", "-y", "acme-italy", "wwft-market-it"]]


def test_an_official_pack_installs_by_its_id(installer):
    plugins.add(markets.MARKETS, "it")
    assert installer.ran == [
        [sys.executable, "-m", "pip", "install", "git+https://github.com/nofeed/wwft-market-it", PINNED]
    ]


UV_PRINTS = "wwft runs as a uv tool: run this, then restart a running wwft server:\n  "
RECEIPT = """[tool]
requirements = [
    { name = "wwft", specifier = ">=0.1" },
    { name = "wwft-source-x", extras = ["a", "b"], git = "ssh://git@github.com/o/x?subdirectory=p&rev=v1" },
    { name = "acme-packs", editable = "/src/acme packs" },
    { name = "pkg", marker = "sys_platform == 'linux'", specifier = "==1.0" },
    { name = "local", directory = "/src/local" },
    { name = "wheel", path = "/w/wheel-1.0-py3-none-any.whl" },
    { name = "zip", url = "https://x.example/zip-1.0.zip", subdirectory = "sub" },
    { name = "lfs", git = "https://x.example/lfs?branch=main&lfs=true" },
    { name = "tagged", git = "https://x.example/tagged?tag=v2" },
]
python = "3.12"
entrypoints = [{ name = "wwft", install-path = "/bin/wwft", from = "wwft" }]
"""
KEPT = (
    "uv tool install --force --python 3.12 'wwft>=0.1'"
    " --with 'wwft-source-x[a,b] @ git+ssh://git@github.com/o/x@v1#subdirectory=p'"
    " --with-editable '/src/acme packs'"
    " --with 'pkg==1.0 ; sys_platform == '\"'\"'linux'\"'\"''"
    " --with 'local @ file:///src/local'"
    " --with 'wheel @ file:///w/wheel-1.0-py3-none-any.whl'"
    " --with 'zip @ https://x.example/zip-1.0.zip#subdirectory=sub'"
    " --with 'lfs @ git+https://x.example/lfs@main#lfs=true'"
    " --with 'tagged @ git+https://x.example/tagged@v2'"
)


def test_under_uv_add_prints_the_install_that_keeps_every_plugin(installer, uv_tool, capsys):
    uv_tool.write_text(RECEIPT)
    assert cli.main(["market", "add", REPO]) == 0
    assert capsys.readouterr().out == f"{UV_PRINTS}{KEPT} --with git+{REPO}\n"
    assert installer.ran == []


def test_under_uv_remove_prints_the_install_without_the_package(installer, uv_tool, capsys):
    uv_tool.write_text(RECEIPT)
    installer.state.dists.append(_dist("Acme_Packs", "de"))
    assert cli.main(["market", "remove", "de"]) == 0
    assert capsys.readouterr().out == f"{UV_PRINTS}{KEPT.replace(" --with-editable '/src/acme packs'", '')}\n"
    assert installer.ran == []


def test_under_uv_an_editable_wwft_stays_editable(installer, uv_tool, capsys):
    uv_tool.write_text(
        '[tool]\nrequirements = [{ name = "wwft", extras = ["embeddings"], editable = "/src/wwft" }]'
    )
    assert cli.main(["source", "add", REPO]) == 0
    expected = f"uv tool install --force --editable '/src/wwft[embeddings]' --with git+{REPO}"
    assert capsys.readouterr().out == f"{UV_PRINTS}{expected}\n"


@pytest.mark.parametrize(
    "recorded",
    ["https://github.com/someone/wwft-market-de?rev=v1", "https://github.com/someone/wwft-market-de"],
)
def test_under_uv_adding_a_recorded_repository_again_replaces_it(installer, uv_tool, capsys, recorded):
    uv_tool.write_text(
        f'[tool]\nrequirements = [{{ name = "wwft" }}, {{ name = "wwft-market-de", git = "{recorded}" }},'
        ' { name = "other", git = "https://github.com/someone/other?rev=v1" }]'
    )
    assert cli.main(["market", "add", f"{REPO}@v2"]) == 0
    expected = "uv tool install --force wwft --with 'other @ git+https://github.com/someone/other@v1'"
    assert capsys.readouterr().out == f"{UV_PRINTS}{expected} --with git+{REPO}@v2\n"


def test_under_uv_a_pack_still_in_your_markets_is_not_removed(installer, uv_tool, capsys):
    uv_tool.write_text(RECEIPT)
    cli.main(["set", "markets", "it"])
    capsys.readouterr()
    assert cli.main(["market", "remove", "it"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "still in your markets" in err


def test_under_uv_removing_a_package_not_installed_with_with_says_so(installer, uv_tool, capsys):
    uv_tool.write_text('[tool]\nrequirements = [{ name = "wwft" }]')
    installer.state.dists.append(_dist("acme-packs", "de"))
    assert cli.main(["market", "remove", "de"]) == 0
    assert capsys.readouterr().out == (
        f"{UV_PRINTS}uv tool install --force wwft\n"
        "acme-packs was not installed with --with:"
        " this command removes it only if no other plugin needs it.\n"
    )
    assert installer.ran == []


def test_under_uv_source_remove_prints_the_install_without_it(installer, uv_tool, capsys):
    uv_tool.write_text(RECEIPT)
    installer.state.dists.append(_source_dist("wwft-source-x", "x"))
    assert cli.main(["source", "remove", "x"]) == 0
    dropped = " --with 'wwft-source-x[a,b] @ git+ssh://git@github.com/o/x@v1#subdirectory=p'"
    assert capsys.readouterr().out == f"{UV_PRINTS}{KEPT.replace(dropped, '')}\n"
    assert installer.ran == []


@pytest.mark.parametrize(
    ("receipt", "records"),
    [
        ('requirements = [{ name = "wwft" }]\n[tool.options]\nindex-url = "https://i.example"', "options"),
        ('requirements = [{ name = "wwft" }]\nconstraints = [{ name = "x" }]', "constraints"),
        ('requirements = [{ name = "wwft", index = "https://i.example" }]', "index for wwft"),
        (
            'requirements = [{ name = "wwft", editable = "/w", marker = "os_name == \'nt\'" }]',
            "marker for wwft",
        ),
        ("requirements = [", "no [tool] requirements"),
        ("python = '3.12'", "no [tool] requirements"),
        ("requirements = []", "requirements or a python it can't read"),
        ("requirements = [{ editable = '/w' }]", "requirements or a python it can't read"),
        ("requirements = ['wwft']", "requirements or a python it can't read"),
        ("requirements = [{ name = 'wwft' }]\npython = 3", "requirements or a python it can't read"),
        ('requirements = [{ name = "wwft", git = "https://x.example/w?path=w.whl" }]', "the git source"),
        ('requirements = [{ name = "wwft", git = "https://x.example/w#0123abc" }]', "the git source"),
    ],
)
def test_under_uv_a_receipt_wwft_cannot_rebuild_is_left_to_you(installer, uv_tool, capsys, receipt, records):
    uv_tool.write_text(f"[tool]\n{receipt}")
    assert cli.main(["market", "add", REPO]) == 1
    err = capsys.readouterr().err
    assert f"can't rebuild the uv tool command: {uv_tool} records {records}" in err
    assert installer.ran == []


def test_cli_market_list(capsys, monkeypatch):
    monkeypatch.setattr(markets, "MARKETS", replace(markets.MARKETS, official={"de": "https://x.example/de"}))
    register_packs(monkeypatch, EntryPoint("zz", "test_packs:broken_pack", GROUP))
    cli.main(["set", "markets", "it"])
    capsys.readouterr()
    assert cli.main(["market", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "it  Italy (IT)  active"
    assert lines[1].startswith("zz  broken: market pack test_packs:broken_pack is invalid")
    assert lines[2] == "de  not installed: wwft market add de"
    assert lines[3:] == ["more plugins: https://github.com/nofeed/wwft#known-plugins"]


def test_cli_market_list_ends_with_the_plugins_link_when_nothing_is_left_to_add(capsys, monkeypatch):
    monkeypatch.setattr(markets, "MARKETS", replace(markets.MARKETS, official={}))
    assert cli.main(["market", "list"]) == 0
    assert capsys.readouterr().out.splitlines()[-1:] == [
        "more plugins: https://github.com/nofeed/wwft#known-plugins"
    ]


async def test_list_and_set_markets_from_the_chat_even_before_setup():
    async with Client(build_server()) as client:
        error, body = await call(client, "set_markets", {"markets": ["it", "it"]})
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


def test_it_comes_from_its_own_package():
    assert list(entry_points(group=GROUP, name="it")) == [IT]


def _source_dist(package, *ids):
    return dist(package, *(EntryPoint(name, f"{package.replace('-', '_')}:Source", SOURCES) for name in ids))


def test_a_source_installs_by_git_url_and_reports_what_it_registered(installer, capsys):
    installer.state.installs = [_source_dist("wwft-source-iprogrammatori", "iprogrammatori")]
    assert cli.main(["source", "add", "https://github.com/nofeed/wwft-source-iprogrammatori"]) == 0
    assert installer.ran == [
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "git+https://github.com/nofeed/wwft-source-iprogrammatori",
            PINNED,
        ]
    ]
    out = capsys.readouterr().out
    assert "sources added: iprogrammatori. Switch them on with `wwft set sources.enabled`" in out


def test_source_add_says_when_the_package_is_no_source(installer, capsys):
    installer.state.installs = [_dist("wwft-market-de", "de")]
    assert cli.main(["source", "add", REPO]) == 0
    assert "registers no new wwft.sources entry: not a wwft source" in capsys.readouterr().out


def test_a_failed_install_reports_nothing(installer, capsys, monkeypatch):
    monkeypatch.setattr(plugins, "run", lambda command: 2)
    assert cli.main(["source", "add", REPO]) == 2
    assert capsys.readouterr().out == ""


def test_source_remove_uninstalls_the_package_that_registers_it(installer):
    installer.state.dists.append(_source_dist("wwft-source-acme", "acme"))
    assert cli.main(["source", "remove", "acme"]) == 0
    assert installer.ran == [[sys.executable, "-m", "pip", "uninstall", "-y", "wwft-source-acme"]]


@pytest.mark.parametrize(
    ("dists", "error"),
    [
        ([_source_dist("wwft", "lever")], "lever is built into wwft"),
        ([_source_dist("wwft", "lever"), _source_dist("acme", "lever")], "lever is built into wwft"),
        ([], "no source 'lever' is installed"),
    ],
)
def test_core_and_missing_sources_are_not_removed(installer, capsys, dists, error):
    installer.state.dists += dists
    assert cli.main(["source", "remove", "lever"]) == 1
    assert error in capsys.readouterr().err
    assert installer.ran == []


def test_cli_source_list(capsys, monkeypatch):
    monkeypatch.setattr(
        source_packages,
        "SOURCES",
        replace(
            source_packages.SOURCES,
            official={
                "fake": "https://x.example/f",
                "de": "https://x.example/d",
                "en": "https://x.example/e",
            },
        ),
    )
    register_sources(monkeypatch, ("fake", "support.fake_source:FakeSource"), ("zz", "no_such_module:Source"))
    assert cli.main(["source", "list"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "fake  Fake jobs  third-party unknown",
        "no_such_module:Source  broken: No module named 'no_such_module'",
        "de  not installed: wwft source add de",
        "en  not installed: wwft source add en",
        "more plugins: https://github.com/nofeed/wwft#known-plugins",
    ]
