import logging
import os
import sys

from mcp import Client, StdioServerParameters

from wwft.server import SETUP_REQUIRED, build_server
from wwft.settings import open_store, setup_complete


def gated_server():
    server = build_server()
    server.add_tool(lambda: "ran", name="gated_probe")
    return server


async def call(client, name, args=None):
    result = await client.call_tool(name, args or {})
    return result.is_error, (result.structured_content or result.content[0].text)


async def test_other_tools_refuse_until_setup_is_done(resume_file):
    async with Client(gated_server()) as client:
        assert await call(client, "gated_probe") == (True, SETUP_REQUIRED)
        error, body = await call(client, "status")
        assert not error and body["setup_complete"] is False
        await call(client, "setup", {"resume": str(resume_file("minimal", "md")), "claims": []})
        assert await call(client, "gated_probe") == (False, "ran")


async def test_setup_in_two_calls_checks_every_quote(resume_file, caplog):
    caplog.set_level(logging.DEBUG)
    path = str(resume_file("it", "pdf"))
    async with Client(build_server()) as client:
        error, first = await call(client, "setup", {"resume": path})
        assert not error
        assert "Sede: Milano" in first["resume_text"]
        assert "claims" in first["instructions"]
        families = {family["id"]: family["name"] for family in first["role_families"]}
        assert (families["fullstack"], families["sales"]) == ("Full-stack", "Sales")
        claims = [
            {"field": "locations", "value": ["Milano"], "quotes": ["Sede: Milano"]},
            {
                "field": "salary_floor",
                "value": {"amount": 50000, "currency": "EUR"},
                "quotes": ["RAL 50.000"],
            },
            {"field": "sources.adzuna.app_key", "value": "x", "quotes": ["Milano"]},
            {"field": "role_families", "value": ["astronaut"], "quotes": ["Sviluppatrice Full Stack"]},
        ]
        answers = {"remote": "hybrid", "sources.adzuna.app_id": "test-id"}
        error, done = await call(client, "setup", {"resume": path, "claims": claims, "answers": answers})
    assert not error
    assert done["setup_complete"] is True
    assert done["rejected_claims"] == ["salary_floor", "sources.adzuna.app_key", "role_families"]
    assert done["preferences"]["locations"] == {"value": ["Milano"], "source": "resume"}
    assert done["preferences"]["markets"] == {"value": ["it"], "source": "resume"}
    assert done["confirm_markets"].startswith("Set from your locations: it.")
    assert done["preferences"]["remote"] == {"value": "hybrid", "source": "user"}
    assert "salary_floor" in done["unknown_fields"]
    assert done["keys_configured"]["sources.adzuna.app_id"] is True
    assert "Giulia" not in caplog.text


async def test_setup_errors_come_back_as_tool_errors(tmp_path):
    async with Client(build_server()) as client:
        error, body = await call(client, "setup", {"resume": "https://www.linkedin.com/in/x"})
        assert error and "Save to PDF" in body
        error, body = await call(client, "setup", {"resume": str(tmp_path / "missing.pdf")})
        assert error and "could not open" in body


async def test_update_preferences_validates_and_logs():
    async with Client(build_server()) as client:
        assert await call(client, "update_preferences", {"field": "locations", "value": ["Milan"]}) == (
            False,
            {"field": "locations", "value": ["Milan"]},
        )
        error, body = await call(client, "update_preferences", {"field": "remote", "value": "maybe"})
        assert error and "invalid value for remote" in body
        error, body = await call(client, "update_preferences", {"field": "locations", "value": None})
        assert body == {"field": "locations", "value": None}
    with open_store() as store:
        assert store.conn.execute("SELECT count(*) FROM preference_changes").fetchone()[0] == 2


async def test_stdio_server_end_to_end(resume_file):
    # The stdio client passes only a safe subset of the environment; WWFT_HOME must be explicit.
    env = {"WWFT_HOME": os.environ["WWFT_HOME"]}
    params = StdioServerParameters(command=sys.executable, args=["-m", "wwft", "serve"], env=env)
    async with Client(params) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert tools == {"setup", "update_preferences", "status", "search_jobs", "get_job", "list_sources"}
        error, done = await call(
            client,
            "setup",
            {"resume": str(resume_file("en", "md")), "claims": [], "answers": {"remote": "any"}},
        )
        assert not error and done["setup_complete"]
    with open_store() as store:
        assert setup_complete(store.conn)
