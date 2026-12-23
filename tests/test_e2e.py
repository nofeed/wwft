"""The MVP "done when" scenario (00-overview, 01e), driven through the MCP tools a chat calls."""

import re
import socket
from collections import Counter

import pytest
import respx
from conftest import PUBLIC_ADDRESS
from mcp import Client
from support.source_mocks import fixture, mock_sources

from wwft.server import build_server
from wwft.verify import ORDER, label

FLOOR = 45000
PROFILE = {
    "locations": ["Milano"],
    "role_families": ["backend", "platform"],
    "remote": "any",
    "work_rights": ["EU"],
    "salary_floor": {"amount": FLOOR, "currency": "EUR"},
    "day_rate_floor": {"amount": 300, "currency": "EUR"},
    "spoken_languages": [{"language": "it", "level": "native"}, {"language": "en", "level": "C1"}],
    "sources.adzuna.app_id": "test-id",
    "sources.adzuna.app_key": "test-key",
}
STATED_PAY = re.compile(r"(?:\d+|\?)-(\d+) EUR per year")


def _watched_board(routes: dict[str, respx.Route]) -> None:
    posting = fixture("lever_prima.json")[0]  # type: ignore[index]
    low = {"min": 30000, "max": 35000, "currency": "EUR", "interval": "per-year-salary"}
    day_rate = "Collaborazione in P.IVA, tariffa 200 €/giorno."
    routes["lever_prima_eu"].respond(
        json=[
            posting,
            posting | {"id": "low", "text": "Backend Developer", "salaryRange": low},
            posting
            | {"id": "day", "text": "Platform Engineer", "descriptionPlain": day_rate, "salaryRange": None},
        ]
    )


async def _tool(client: Client, name: str, args: dict[str, object]) -> dict:
    result = await client.call_tool(name, args)
    assert not result.is_error, result.content
    return result.structured_content or {}


@respx.mock
async def test_a_saved_italy_search_meets_the_mvp_done_when(resume_file):
    _watched_board(mock_sources(respx.mock))
    async with Client(build_server()) as client:
        done = await _tool(
            client, "setup", {"resume": str(resume_file("en", "md")), "claims": [], "answers": PROFILE}
        )
        assert done["setup_complete"] and done["rejected_answers"] == {}
        assert done["preferences"]["markets"]["value"] == ["it"]
        blacklist = {"which": "blacklist", "action": "add", "kind": "company", "value": "Epsilon"}
        await _tool(client, "update_list", {"change": blacklist})
        applied = {"company": "Acme Italia", "title": "Senior Backend Engineer, ibrido", "location": "Milano"}
        await _tool(client, "track_application", {"application": applied | {"status": "applied"}})

        await _tool(client, "save_search", {"name": "italy"})
        first = await _tool(client, "run_saved_search", {"name": "italy", "only_new": True})
        shown = first["jobs"]
        assert shown and first["already_seen"] == 0 and first["next_cursor"] is None

        names = {source["name"] for job in shown for source in job["sources"]}
        assert {"Lever", "found via Adzuna"} <= names

        groups = [job["verification_category"] for job in shown]
        rank = {label(category): n for n, category in enumerate(ORDER)}
        assert [rank[group] for group in groups] == sorted(rank[group] for group in groups)
        assert all(job["verification_explanation"] for job in shown)
        share = {group: round(100 * n / len(groups)) for group, n in Counter(groups).items()}
        assert list(first["verification_share"].items()) == list(share.items())

        for job in shown:
            if stated := STATED_PAY.fullmatch(job["salary"] or ""):
                assert int(stated[1]) >= FLOOR, job
        assert first["set_aside"]

        again = await _tool(client, "run_saved_search", {"name": "italy", "only_new": True})
        assert again["jobs"] == [] and again["already_seen"] == len(shown)
        assert again["set_aside"] == first["set_aside"]

        listed = await _tool(client, "list_filtered", {"query": {"saved_search": "italy", "limit": 100}})
        # A summary line is the deciding reason's explanation, plus the ads' quotes when it has any.
        deciding = Counter(job["set_aside"][0]["explanation"] for job in listed["jobs"])
        assert deciding == {reason.split(' ("')[0]: n for reason, n in first["set_aside"].items()}
        assert all(job["set_aside"][0]["what_would_change"] for job in listed["jobs"])
        codes = {(job["company"], job["title"]): job["set_aside"][0]["code"] for job in listed["jobs"]}
        assert codes[("Prima Assicurazioni", "Backend Developer")] == "below_salary_floor"
        assert codes[("Prima Assicurazioni", "Platform Engineer")] == "below_day_rate_floor"
        assert codes[("Epsilon", "Software Engineer")] == "blacklisted"
        assert codes[("Acme Italia", "Senior Backend Engineer, ibrido")] == "already_applied"
        assert not set(codes) & {(job["company"], job["title"]) for job in shown}

        higher = {"field": "salary_floor", "value": {"amount": 60000, "currency": "EUR"}}
        raised = await _tool(client, "update_preferences", higher)
        undone = await _tool(client, "undo_change", {"change_id": raised["change_id"]})
        assert undone["value"] == PROFILE["salary_floor"]
        config = await _tool(client, "get_config", {})
        assert config["salary_floor"] == {"value": PROFILE["salary_floor"], "layer": "global"}


def test_no_test_reaches_the_network():
    with socket.socket() as sock, pytest.raises(pytest.fail.Exception, match="tests stay offline"):
        sock.connect((PUBLIC_ADDRESS, 80))
