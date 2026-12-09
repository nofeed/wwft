import ast
import re
import sqlite3
from pathlib import Path

import pytest
from mcp import Client

import wwft
from wwft import db, messages, pipeline
from wwft.contracts import ReasonCode, ResultRow, SetAside
from wwft.messages import t
from wwft.server import ALWAYS_ALLOWED, SETUP_REQUIRED, build_server
from wwft.settings import ALIASES, DECLARED, NO_DEFAULT, SETTINGS

SRC = Path(wwft.__file__).parent
CODE = re.compile(r"^[a-z_]+(\.[a-z_0-9]+)+$")
SETUP_TOOLS = {"setup", "import_resume", "update_preferences", "undo_change", "list_sources", "status"}


def _message_calls():
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            name = function.id if isinstance(function, ast.Name) else getattr(function, "attr", "")
            owner = getattr(function, "value", None)
            is_message = name == "t" or (name == "of" and getattr(owner, "id", "") == "Message")
            if is_message and path.name != "messages.py":  # messages.py renders a code it was given
                yield path.name, node


def test_every_message_has_a_dotted_code_and_a_default():
    calls = list(_message_calls())
    assert len(calls) > 30
    for where, node in calls:
        code = node.args[0]
        assert isinstance(code, ast.Constant), f"{where}:{node.lineno} code is not a literal"
        assert CODE.match(code.value), f"{where}:{node.lineno} {code.value!r} is not a dotted code"
        assert len(node.args) >= 2, f"{where}:{node.lineno} {code.value!r} has no default"


def test_every_search_reason_code_is_in_the_enum():
    codes = {node.args[0].value for _, node in _message_calls() if node.args[0].value.startswith("job.")}
    assert codes
    assert {code.removeprefix("job.") for code in codes} <= {code.value for code in ReasonCode}


def test_a_locale_catalog_replaces_the_default_without_touching_the_call_site(monkeypatch):
    assert t("x.y", "hello {name}", name="Ada") == "hello {name}".format(name="Ada")
    monkeypatch.setitem(messages.CATALOGS, "it", {"x.y": "ciao {name}"})
    monkeypatch.setattr(messages, "LOCALE", "it")
    assert t("x.y", "hello {name}", name="Ada") == "ciao Ada"
    assert t("x.other", "hello") == "hello"


def test_result_row_leaves_unfilled_fields_out_and_carries_the_new_ones():
    base = {
        "id": 1, "title": "T", "company": None, "location": None, "remote": "remote",
        "work_mode_evidence": None, "salary": None, "posted_at": None, "sources": [], "flags": [],
    }  # fmt: skip
    assert ResultRow(**base).output() == base
    aside = SetAside(code=ReasonCode.BLACKLISTED, explanation="on your list", evidence="Acme")
    row = ResultRow(**base, set_aside=[aside], already_applied="on 3 Nov via Adzuna")
    assert row.output()["set_aside"] == [
        {"code": "blacklisted", "explanation": "on your list", "evidence": "Acme"}
    ]


async def test_stages_run_in_the_fixed_order_and_a_lane_adds_one_by_registering(monkeypatch):
    assert pipeline.STAGE_ORDER == (
        "normalise", "employer", "extract", "lists", "filters", "score", "verify", "present",
    )  # fmt: skip
    assert set(pipeline.STAGES) == set(pipeline.STAGE_ORDER)
    monkeypatch.setattr(pipeline, "STAGES", dict.fromkeys(pipeline.STAGE_ORDER, pipeline.pass_through))
    assert await pipeline.run(None) == []  # type: ignore[arg-type]
    seen: list[str] = []

    for name in ("present", "extract"):

        @pipeline.stage(name)
        async def recorded(candidates, ctx, name=name):
            seen.append(name)
            return [*candidates, name]

    assert await pipeline.run(None) == ["extract", "present"]  # type: ignore[arg-type]
    assert seen == ["extract", "present"]
    with pytest.raises(KeyError):
        pipeline.stage("unknown")(pipeline.pass_through)


def _fake_migrations(monkeypatch, tmp_path, numbers):
    for number in numbers:
        (tmp_path / f"{number:04d}_t.sql").write_text(f"INSERT INTO log VALUES ({number});")
    monkeypatch.setattr(db, "files", lambda _: tmp_path)


def test_every_migration_is_in_core_or_a_lane_range():
    numbers = [number for number, _ in db.migrations()]
    assert numbers
    assert all(any(number in r for r in db.MIGRATION_RANGES.values()) for number in numbers)
    ranges = list(db.MIGRATION_RANGES.values())
    assert all(a.stop == b.start for a, b in zip(ranges, ranges[1:], strict=False))
    assert (ranges[0].start, ranges[-1].stop) == (1, 500)


def test_migrations_apply_in_numeric_order_across_ranges(monkeypatch, tmp_path):
    _fake_migrations(monkeypatch, tmp_path, [150, 99, 100])
    assert [number for number, _ in db.migrations()] == [99, 100, 150]
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE log (n INTEGER)")
    db.migrate(conn)
    assert [row[0] for row in conn.execute("SELECT n FROM log ORDER BY rowid")] == [99, 100, 150]
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 150


def test_every_setting_is_declared_once_with_a_description_and_a_valid_default():
    names = [spec.name for spec in DECLARED]
    assert len(names) == len(set(names)) == len(SETTINGS)
    assert all(spec.help.strip() for spec in DECLARED)
    for spec in DECLARED:
        if spec.default not in (NO_DEFAULT, None):  # None: no override of the packs' own list
            assert spec.type.validate_python(spec.default) == spec.default
    assert not set(ALIASES) & set(names)
    assert set(ALIASES.values()) <= set(names)


async def test_every_tool_is_gated_or_on_the_exemption_list():
    async with Client(build_server()) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert ALWAYS_ALLOWED <= SETUP_TOOLS
        for name in sorted(tools - SETUP_TOOLS):
            result = await client.call_tool(name, {})
            assert result.is_error
            assert result.content[0].text == SETUP_REQUIRED, f"{name} is neither gated nor exempt"
