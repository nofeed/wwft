import asyncio
import json
import logging
from datetime import date, timedelta

import httpx
import pytest
import respx
from mcp import Client
from support.source_mocks import mock_sources

import wwft.search as search
from wwft import embeddings
from wwft.search import Judge, SearchFilters, plan, search_jobs
from wwft.server import build_server
from wwft.settings import mark_setup_complete, set_setting


@pytest.fixture
def ready(store):
    for name, value in {
        "role_families": ["backend", "platform"],
        "locations": ["Milano"],
        "remote": "any",
        "salary_floor": {"amount": 45000, "currency": "EUR"},
        "sources.adzuna.app_id": "test-id",
        "sources.adzuna.app_key": "test-key",
    }.items():
        set_setting(store, name, value, "user")
    mark_setup_complete(store.conn)
    return store


def _by_title(result):
    return {(job["title"], job["company"]): job for job in result["jobs"]}


@respx.mock
async def test_one_search_merges_every_source_and_explains_what_it_set_aside(ready):
    mock_sources(respx.mock)
    result = await search_jobs(ready, SearchFilters())
    statuses = {(s["source"], s["scope"]): (s["status"], s.get("count")) for s in result["sources"]}
    assert statuses == {
        ("adzuna", "it"): ("fetched", 6),
        ("arbeitnow", "remote"): ("fetched", 2),
        ("lever", "prima"): ("fetched", 1),
        ("lever", "musixmatch"): ("fetched", 0),
        ("remotive", "remote"): ("fetched", 3),
    }
    assert result["set_aside"] == {
        "other role family": 1,
        "outside your locations": 1,
        "below your salary floor": 1,
        "hiring region excludes your markets": 1,
    }
    assert result["applied_preferences"] == {
        "role_families": ["backend", "platform"],
        "locations": ["Milano"],
        "remote": "any",
        "salary_floor": {"amount": 45000, "currency": "EUR"},
    }
    jobs = _by_title(result)
    assert result["total"] == len(jobs) == 7
    scores = [job["score"] for job in result["jobs"]]
    assert scores == sorted(scores, reverse=True)
    assert result["ranking"] == {"model": embeddings.DEFAULT_MODEL, "semantic": "no resume or no jobs"}
    merged = jobs[("Senior Backend Engineer", "Prima Assicurazioni")]
    assert [s["name"] for s in merged["sources"]] == ["Adzuna", "Lever career pages"]
    assert merged["posted_at"] == "2025-11-24"
    assert jobs[("Software Engineer", "Epsilon")]["flags"] == ["role family unclear"]
    assert jobs[("Platform Engineer", "Nowhere Inc")]["flags"] == ["hiring region not stated"]
    assert jobs[("Backend Developer", "Berlin GmbH")]["flags"] == ["hiring region not stated"]
    assert jobs[("Backend Engineer", "RemoteCo")]["flags"] == []
    assert all(job["sources"][0]["url"].startswith("https://") for job in result["jobs"])
    assert "approximate_filters" in result and "locations" in result["approximate_filters"]


@respx.mock
async def test_feeds_are_served_from_the_cache_on_the_next_search(ready):
    routes = mock_sources(respx.mock)
    await search_jobs(ready, SearchFilters())
    again = await search_jobs(ready, SearchFilters())
    statuses = {(s["source"], s["scope"]): s["status"] for s in again["sources"]}
    assert statuses[("remotive", "remote")] == "cached"
    assert statuses[("lever", "prima")] == "cached"
    assert statuses[("adzuna", "it")] == "fetched"
    assert routes["remotive"].call_count == 1
    assert routes["adzuna"].call_count == 2
    assert again["total"] == 7


@respx.mock
async def test_a_failing_source_is_reported_and_never_leaks_its_key(ready):
    routes = mock_sources(respx.mock)
    routes["adzuna"].respond(500)
    result = await search_jobs(ready, SearchFilters())
    failed = next(s for s in result["sources"] if s["source"] == "adzuna")
    assert failed == {"source": "adzuna", "scope": "it", "status": "failed", "error": "HTTPStatusError 500"}
    assert "test-key" not in json.dumps(result)
    assert ("Backend Engineer", "RemoteCo") in _by_title(result)


@respx.mock
async def test_api_keys_never_reach_the_logs(ready, caplog):
    mock_sources(respx.mock)
    build_server()
    caplog.set_level(logging.DEBUG)
    await search_jobs(ready, SearchFilters())
    assert "test-key" not in caplog.text


@respx.mock
async def test_a_slow_source_times_out(ready, monkeypatch):
    routes = mock_sources(respx.mock)
    monkeypatch.setattr(search, "SOURCE_TIMEOUT_SECONDS", 0.05)

    async def slow(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json={"jobs": []})

    routes["remotive"].mock(side_effect=slow)
    result = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    assert result["sources"] == [
        {"source": "remotive", "scope": "remote", "status": "failed", "error": "TimeoutError"}
    ]


@respx.mock
async def test_explicit_filters_win_over_preferences(ready):
    mock_sources(respx.mock)
    result = await search_jobs(ready, SearchFilters(query="python", remote="remote", locations=[]))
    assert result["applied_preferences"] == {
        "role_families": ["backend", "platform"],
        "salary_floor": {"amount": 45000, "currency": "EUR"},
    }
    assert result["jobs"] == []
    assert result["set_aside"]["does not match the query"] >= 1
    assert result["set_aside"]["not remote"] == 1


@respx.mock
async def test_paging(ready):
    mock_sources(respx.mock)
    first = await search_jobs(ready, SearchFilters(limit=5))
    second = await search_jobs(ready, SearchFilters(limit=5, cursor=first["next_cursor"]))
    assert (len(first["jobs"]), first["next_cursor"], len(second["jobs"]), second["next_cursor"]) == (
        5,
        "5",
        2,
        None,
    )


def test_plan_explains_inactive_sources(store):
    set_setting(store, "remote", "onsite", "user")
    set_setting(store, "disabled_sources", ["lever"], "user")
    _, statuses = plan(store)
    states = {s["source"]: s["status"] for s in statuses}
    assert states == {
        "adzuna": "needs key: sources.adzuna.app_id, sources.adzuna.app_key",
        "arbeitnow": "covers none of your markets",
        "lever": "switched off (disabled_sources)",
        "remotive": "remote market is off: set remote to remote or any",
    }


def test_own_companies_add_boards(store):
    set_setting(store, "companies", ["lever:acme", "lever:prima"], "user")
    tasks, _ = plan(store)
    assert [t.scope for t in tasks if t.adapter.name == "lever"] == ["prima", "musixmatch", "acme"]


def test_age_and_work_mode_checks():
    judge = Judge(SearchFilters(posted_within_days=7, remote="hybrid"), [], {"it"}, None, set(), set(), {})
    today = date.today().isoformat()
    old = (date.today() - timedelta(days=30)).isoformat()
    job = {"id": 1, "title": "x", "remote": "onsite", "location": "Milano", "salary_min": None,
           "salary_max": None, "currency": None, "hiring_region": None}  # fmt: skip
    assert judge.verdict(job | {"posted_at": today}) == ("not hybrid or remote", [])
    assert judge.verdict(job | {"posted_at": old, "remote": "remote"}) == ("posted more than 7 days ago", [])
    assert judge.verdict(job | {"posted_at": None, "remote": "unknown", "location": None}) == (
        None, ["work mode not stated"],
    )  # fmt: skip


@respx.mock
async def test_search_tools_over_mcp(ready):
    mock_sources(respx.mock)
    async with Client(build_server()) as client:
        found = (await client.call_tool("search_jobs", {})).structured_content
        job_id = found["jobs"][0]["id"]
        job = (await client.call_tool("get_job", {"job_id": job_id})).structured_content
        assert job["description"] and job["listings"][0]["url"].startswith("https://")
        missing = await client.call_tool("get_job", {"job_id": 99999})
        assert missing.is_error
        sources = (await client.call_tool("list_sources", {})).structured_content
        assert {s["source"] for s in sources["result"]} == {"adzuna", "arbeitnow", "lever", "remotive"}


async def test_search_is_gated_until_setup():
    async with Client(build_server()) as client:
        result = await client.call_tool("search_jobs", {})
    assert result.is_error
