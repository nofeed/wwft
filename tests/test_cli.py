import logging

import pytest
from support.market_pack import IT, dist

from wwft import cli, config, embeddings, lists, packs, plugins
from wwft.settings import current, open_store, preference_rows, setup_complete, unknown_fields


@pytest.fixture
def answers(monkeypatch):
    """Feed `input()` from a list; running out raises EOFError like a closed terminal."""

    def feed(*lines):
        queue = list(lines)

        def fake_input(prompt=""):
            print(prompt, end="")
            if not queue:
                raise EOFError
            return queue.pop(0)

        monkeypatch.setattr("builtins.input", fake_input)

    return feed


def test_init_end_to_end_with_an_english_pdf(answers, resume_file, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    answers(
        str(resume_file("en", "pdf")),
        "Turin, Milan",  # locations: change
        "",  # markets: confirm what the locations suggest
        "",  # role families: accept backend, platform
        "",  # skills: accept what the resume names
        "",  # remote: accept
        "a lot",  # salary floor: invalid, asked again
        "55000 EUR",
        "",  # spoken languages: accept
        "",  # work rights: confirm what the locations suggest
        "Acme",  # blacklist: no kind, asked again
        "company: Acme; keyword: gambling",
        "test-id",  # adzuna app id
        "",  # adzuna app key: skip
        "",  # jooble key: skip
    )
    assert cli.main(["init"]) == 0
    out = capsys.readouterr().out
    assert 'the resume says "Italian: native"; "English (C1"; "German – B1"' in out
    assert "amount and currency" in out
    assert "Still unknown" not in out
    assert out.endswith("more plugins: https://github.com/nofeed/wwft#known-plugins\n")
    assert "Role families you can choose from: " in out
    assert "- Adzuna: sign up at developer.adzuna.com" in out and "- Jooble: fill in the API form" in out
    with open_store() as store:
        rows = preference_rows(store.conn)
        assert setup_complete(store.conn)
        assert unknown_fields(store.conn) == []
        assert config.get_key(store.paths, "adzuna", "app_id") == "test-id"
    assert rows["role_families"] == {"value": ["backend", "platform"], "source": "resume"}
    assert rows["locations"] == {"value": ["Turin", "Milan"], "source": "user"}
    assert rows["salary_floor"]["value"] == {"amount": 55000, "currency": "EUR"}
    assert rows["markets"] == {"value": ["it"], "source": "user"}
    assert "Your locations suggest these markets" in out
    assert "work_rights: your locations (Turin, Milan) suggest it" in out
    assert rows["work_rights"] == {"value": ["eu"], "source": "user"}
    assert "Example Payments" not in caplog.text
    with open_store() as store:
        assert [(e["kind"], e["value"]) for e in lists.get_lists(store.conn)["blacklist"]] == [
            ("company", "Acme"),
            ("keyword", "gambling"),
        ]


def test_init_retries_a_bad_resume_and_reads_italian_docx(answers, resume_file, tmp_path, capsys):
    answers(
        str(tmp_path / "missing.pdf"),
        "https://www.linkedin.com/in/x",
        str(resume_file("it", "docx")),
        "",
        "",
    )
    assert cli.main(["init"]) == 1  # answers run out at locations: cancelled
    out = capsys.readouterr().out
    assert "could not open" in out and "Save to PDF" in out
    assert '"Sede: Milano"; "Residenza: Bologna"' in out


def test_init_on_a_resume_that_states_nothing_asks_everything(answers, resume_file, capsys):
    answers(str(resume_file("minimal", "md")), *[""] * 12)
    assert cli.main(["init"]) == 0
    out = capsys.readouterr().out
    assert "the resume says" not in out
    assert "Loading the ranking model" not in out
    unknown = "markets, role_families, skills, locations, remote, salary_floor, spoken_languages, work_rights"
    assert f"Still unknown: {unknown}." in out


def test_a_wrong_market_is_asked_again(answers, resume_file, capsys):
    answers(str(resume_file("minimal", "md")), "", "remote", *[""] * 11)
    assert cli.main(["init"]) == 0
    assert "Remote jobs aren't a market" in capsys.readouterr().out


@pytest.fixture
def no_packs(monkeypatch):
    installed = []
    monkeypatch.setattr(packs, "distributions", lambda: installed)
    return installed


def test_init_offers_to_install_a_chosen_market_that_is_missing(
    answers, resume_file, capsys, monkeypatch, no_packs
):
    def run(command):
        no_packs.append(dist("wwft-market-it", IT))
        return 0

    monkeypatch.setattr(plugins, "run", run)
    answers(str(resume_file("minimal", "md")), "", "it", "y", *[""] * 17)
    assert cli.main(["init"]) == 0
    out = capsys.readouterr().out
    assert "The it market pack is not installed." in out and "market packs added: it." in out
    with open_store() as store:
        assert current(store.conn, "markets") == ["it"]


def test_init_installs_nothing_without_a_yes(answers, resume_file, capsys, monkeypatch, no_packs):
    monkeypatch.setattr(plugins, "run", lambda command: pytest.fail("installed without a yes"))
    answers(str(resume_file("minimal", "md")), "", "it", "", *[""] * 17)
    assert cli.main(["init"]) == 0
    assert "no market installed: wwft market add it" in capsys.readouterr().out


@pytest.mark.usefixtures("no_packs")
def test_under_uv_init_prints_the_install_command_and_stops(
    answers, resume_file, capsys, monkeypatch, uv_tool
):
    uv_tool.write_text('[tool]\nrequirements = [{ name = "wwft" }]\n')
    monkeypatch.setattr(plugins, "run", lambda command: pytest.fail("installed under uv"))
    answers(str(resume_file("minimal", "md")), "", "it", "y")
    with pytest.raises(SystemExit) as stopped:
        cli.main(["init"])
    assert stopped.value.code == 0
    out = capsys.readouterr().out
    assert out.endswith(
        "uv tool install --force wwft --with git+https://github.com/nofeed/wwft-market-it\n"
        "Run it, then `wwft init` again.\n"
    )
    with open_store() as store:
        assert not setup_complete(store.conn)


@pytest.mark.usefixtures("no_packs")
def test_under_uv_init_goes_on_when_the_receipt_cannot_be_rebuilt(answers, resume_file, capsys, uv_tool):
    uv_tool.write_text("[tool]\nrequirements = [")
    answers(str(resume_file("minimal", "md")), "", "it", "y", *[""] * 17)
    assert cli.main(["init"]) == 0
    out = capsys.readouterr().out
    assert f"  can't rebuild the uv tool command: {uv_tool} records no [tool] requirements" in out
    assert "Setup complete." in out


def test_rerunning_init_keeps_current_values(answers, resume_file, capsys):
    cli.main(["set", "skills", "ruby"])
    cli.main(["set", "locations", "Milano"])
    cli.main(["set", "work_rights", "EU, ch"])
    answers(str(resume_file("minimal", "md")), *[""] * 12)
    cli.main(["init"])
    out = capsys.readouterr().out
    assert "[ruby] (Enter keeps it): " in out and "[eu, ch] (Enter keeps it): " in out
    assert "suggest it" not in out
    assert "[unknown] (Enter keeps it)" not in out
    with open_store() as store:
        rows = preference_rows(store.conn)
        assert (rows["skills"]["value"], rows["work_rights"]["value"]) == (["ruby"], ["eu", "ch"])


def test_set(capsys):
    assert cli.main(["set", "spoken_languages", "it native, en C1"]) == 0
    assert cli.main(["set", "sources.adzuna.app_key", "test-key"]) == 0
    assert cli.main(["set", "remote", "unknown"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "spoken_languages = it native, en C1  (change 1; `wwft undo 1` reverts it)",
        "sources.adzuna.app_key = <redacted>  (change 2; `wwft undo 2` reverts it)",
        "remote = unknown  (change 3; `wwft undo 3` reverts it)",
    ]


def test_set_refuses_invalid_values(capsys):
    assert cli.main(["set", "salary_floor", "lots"]) == 1
    assert "amount and currency" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["serve"]])
def test_serve_is_the_default(monkeypatch, argv):
    runs = []
    monkeypatch.setattr(cli, "build_server", lambda: type("S", (), {"run": lambda self, t: runs.append(t)})())
    assert cli.main(argv) == 0
    assert runs == ["stdio"]


def test_init_goes_on_when_the_model_cannot_load(answers, resume_file, capsys, offline_model):
    cli.main(["set", "embedding_model", embeddings.DEFAULT_MODEL])
    answers(str(resume_file("minimal", "md")), *[""] * 12)
    assert cli.main(["init"]) == 0
    assert "could not load it (OSError); searches will rank by skills and date" in capsys.readouterr().out


def test_init_skips_the_model_when_ranking_is_off(answers, resume_file, capsys, fake_model):
    cli.main(["set", "embedding_model", "off"])
    answers(str(resume_file("minimal", "md")), *[""] * 12)
    assert cli.main(["init"]) == 0
    assert "Loading the ranking model" not in capsys.readouterr().out
    assert fake_model == []


@pytest.mark.parametrize(
    ("version", "line"), [("0.1.0", "wwft 0.1.0 (experimental)"), ("0.2.3", "wwft 0.2.3")]
)
def test_version_marks_odd_minors_experimental(monkeypatch, capsys, version, line):
    monkeypatch.setattr(cli, "__version__", version)
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert capsys.readouterr().out == line + "\n"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("sources.max_wait_seconds", "abc"),
        ("search.page_cache_minutes", "ten"),
        ("sources.adzuna.max_locations_per_search", "x"),
    ],
)
def test_set_refuses_non_numbers_in_one_line(capsys, name, value):
    assert cli.main(["set", name, value]) == 1
    err = capsys.readouterr().err
    assert err.startswith(f"wwft: write {name} as a number") and len(err.splitlines()) == 1
