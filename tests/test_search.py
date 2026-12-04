import asyncio
import json
import logging
from dataclasses import replace
from datetime import date, timedelta

import httpx
import pytest
import respx
from mcp import Client
from support.fake_source import FakeSource, register_sources
from support.source_mocks import fixture, mock_sources

import wwft.search as search
from wwft import embeddings
from wwft.search import NO_COVERAGE, Judge, SearchFilters, plan, search_jobs
from wwft.server import build_server
from wwft.settings import SettingError, active_packs, mark_setup_complete, set_setting, write_preference
from wwft.sources import Country


@pytest.fixture
def ready(in_italy):
    store = in_italy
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


def _plan(store):
    return plan(store, active_packs(store.conn))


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
async def test_paging_reads_the_stored_results(ready):
    routes = mock_sources(respx.mock)
    first = await search_jobs(ready, SearchFilters(limit=5))
    calls = routes["adzuna"].call_count
    second = await search_jobs(ready, SearchFilters(limit=5, cursor=first["next_cursor"]))
    assert (len(first["jobs"]), len(second["jobs"]), second["next_cursor"], second["total"]) == (
        5,
        2,
        None,
        7,
    )
    assert {j["id"] for j in first["jobs"]}.isdisjoint({j["id"] for j in second["jobs"]})
    assert routes["adzuna"].call_count == calls
    set_setting(ready, "search.page_cache_minutes", 1, "user")
    ready.conn.execute("UPDATE search_pages SET created_at = '2000-01-01T00:00:00+00:00'")
    with pytest.raises(SettingError, match="run the search again"):
        await search_jobs(ready, SearchFilters(cursor=first["next_cursor"]))
    with pytest.raises(ValueError, match="cursor"):
        SearchFilters(cursor="-3")


def _states(groups):
    return {(group, row["source"]): row["status"] for group, rows in groups.items() for row in rows}


def test_plan_groups_sources_by_country_and_explains_inactive_ones(in_italy):
    set_setting(in_italy, "remote", "onsite", "user")
    set_setting(in_italy, "sources.disabled", ["lever"], "user")
    _, groups = _plan(in_italy)
    states = _states(groups)
    assert states[("it", "adzuna")] == "needs key: sources.adzuna.app_id, sources.adzuna.app_key"
    assert states[("de", "arbeitnow")] == "not in your markets"
    assert states[("company boards", "lever")] == "off: in sources.disabled"
    assert states[("remote", "remotive")] == "remote market is off: set remote to remote or any"
    adzuna = next(row for row in groups["it"] if row["source"] == "adzuna")
    assert (adzuna["origin"], adzuna["legality"]) == ("built-in", "permitted_by_terms")
    assert adzuna["terms_url"].startswith("https://") and adzuna["version"]


def test_a_source_can_be_switched_off_for_one_country(ready):
    set_setting(ready, "sources.disabled", ["adzuna:it"], "user")
    tasks, groups = _plan(ready)
    assert _states(groups)[("it", "adzuna")] == "off for it: in sources.disabled"
    assert "adzuna" not in {task.adapter.info.id for task in tasks}
    log = ready.conn.execute("SELECT new_value FROM preference_changes WHERE field = 'sources.disabled'")
    assert [row[0] for row in log] == ['["adzuna:it"]']


def test_third_party_sources_are_off_until_enabled(in_italy, monkeypatch):
    register_sources(monkeypatch, ("fake", "support.fake_source:FakeSource"))
    set_setting(in_italy, "remote", "any", "user")
    _, groups = _plan(in_italy)
    off = "off: third-party, add it to sources.enabled to switch it on"
    assert _states(groups) == {(NO_COVERAGE, "fake"): off}
    monkeypatch.setattr(FakeSource, "info", replace(FakeSource.info, countries={"it": Country("EUR")}))
    _, groups = _plan(in_italy)
    assert _states(groups) == {("it", "fake"): off}
    set_setting(in_italy, "sources.enabled", ["fake"], "user")
    tasks, groups = _plan(in_italy)
    assert _states(groups) == {("it", "fake"): "active"} and [t.scope for t in tasks] == ["it"]


async def test_search_asks_for_markets_when_unknown(store):
    set_setting(store, "locations", ["Turin"], "user")
    with pytest.raises(SettingError, match="Your locations suggest: it"):
        await search_jobs(store, SearchFilters())


@respx.mock
async def test_english_place_names_match_italian_listings(ready):
    mock_sources(respx.mock)
    result = await search_jobs(ready, SearchFilters(locations=["Milan"], sources=["adzuna"]))
    assert result["applied_preferences"].get("locations") is None
    assert {job["location"] for job in result["jobs"]} == {"Milano"}


@respx.mock
async def test_work_mode_wording_is_tagged_with_evidence_and_filters_count_as_approximate(ready):
    routes = mock_sources(respx.mock)
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"], remote="hybrid"))
    adzuna = result["sources"][0]
    assert adzuna["approximate"] == ["remote", "role_families", "salary_min"]
    assert result["approximate_filters"] == ["remote", "role_families", "salary_min"]
    assert routes["adzuna"].calls.last.request.url.params["where"] == "Milano"
    tagged = ready.conn.execute("SELECT remote, remote_evidence FROM jobs WHERE remote_evidence IS NOT NULL")
    assert {tuple(row) for row in tagged} == {("hybrid", '["ibrido"]')}


@respx.mock
async def test_adzuna_gets_one_call_per_location_up_to_the_cap(ready):
    routes = mock_sources(respx.mock)
    set_setting(ready, "sources.adzuna.max_locations_per_search", 2, "user")
    where = ["Milan", "Torino", "Roma"]
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"], locations=where))
    sent = [call.request.url.params.get("where") for call in routes["adzuna"].calls]
    assert sent == ["Milano", "Torino", None]
    assert result["sources"][0]["approximate"] == ["locations", "role_families", "salary_min"]


@respx.mock
async def test_own_work_mode_phrases_replace_the_packs(ready):
    mock_sources(respx.mock)
    set_setting(ready, "work_mode.phrases", {"remote": ["ibrido"], "hybrid": []}, "user")
    await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    tagged = ready.conn.execute("""SELECT remote FROM jobs WHERE remote_evidence = '["ibrido"]'""")
    assert {row[0] for row in tagged} == {"remote"}


@respx.mock
async def test_a_source_over_its_budget_is_skipped_not_waited_for(ready, monkeypatch):
    routes = mock_sources(respx.mock)
    set_setting(ready, "sources.rate_limits", {"adzuna": 1}, "user")
    sleeps = []
    real_sleep = asyncio.sleep
    monkeypatch.setattr(search.asyncio, "sleep", lambda s: sleeps.append(s) or real_sleep(0))
    await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    again = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    (adzuna,) = again["sources"]
    assert (adzuna["status"], routes["adzuna"].call_count) == ("rate_limited", 1)
    assert adzuna["note"].startswith("rate limited until ")
    assert all(s <= 2 for s in sleeps)


def test_own_companies_add_boards(in_italy):
    store = in_italy
    set_setting(store, "sources.companies", ["lever:acme", "lever:prima"], "user")
    tasks, _ = _plan(store)
    assert [t.scope for t in tasks if t.adapter.info.id == "lever"] == ["prima", "musixmatch", "acme"]


def test_age_and_work_mode_checks():
    filters = SearchFilters(posted_within_days=7, remote="hybrid")
    judge = Judge(filters, [], {"it"}, None, set(), set(), date.today())
    today = date.today().isoformat()
    old = (date.today() - timedelta(days=30)).isoformat()
    job = {"id": 1, "title": "x", "remote": "onsite", "location": "Milano", "salary_min": None,
           "salary_max": None, "currency": None, "hiring_region": None, "disagree": []}  # fmt: skip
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
        groups = (await client.call_tool("list_sources", {})).structured_content
        assert {row["source"] for rows in groups.values() for row in rows} == {
            "adzuna", "arbeitnow", "lever", "remotive",
        }  # fmt: skip
        assert {row["source"]: row["status"] for row in groups["it"]} == {"adzuna": "active"}


async def test_search_without_markets_is_a_tool_error(store):
    mark_setup_complete(store.conn)
    async with Client(build_server()) as client:
        result = await client.call_tool("search_jobs", {})
    assert result.is_error and "Which countries" in result.content[0].text


async def test_search_is_gated_until_setup():
    async with Client(build_server()) as client:
        result = await client.call_tool("search_jobs", {})
    assert result.is_error


@respx.mock
async def test_an_unexpected_error_fails_only_its_own_source(ready, caplog):
    routes = mock_sources(respx.mock)
    routes["remotive"].respond(json=[])  # a list where an object was expected: TypeError in the adapter
    result = await search_jobs(ready, SearchFilters())
    statuses = {(s["source"], s["scope"]): s["status"] for s in result["sources"]}
    remotive = next(s for s in result["sources"] if s["source"] == "remotive")
    assert remotive == {"source": "remotive", "scope": "remote", "status": "failed", "error": "TypeError"}
    assert statuses[("adzuna", "it")] == "fetched" and result["total"] > 0
    assert "Traceback" in caplog.text


@respx.mock
async def test_a_bad_record_is_skipped_and_counted(ready):
    routes = mock_sources(respx.mock)
    body = fixture("adzuna_it.json")
    del body["results"][0]["redirect_url"]
    routes["adzuna"].respond(json=body)
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    (adzuna,) = result["sources"]
    assert (adzuna["status"], adzuna["count"], adzuna["skipped"]) == ("fetched", 5, {"KeyError": 1})


@respx.mock
async def test_a_failed_fetch_counts_against_the_budget_without_hanging_the_next_search(ready):
    routes = mock_sources(respx.mock)
    routes["remotive"].respond(500)
    await search_jobs(ready, SearchFilters(sources=["remotive"]))
    again = await asyncio.wait_for(search_jobs(ready, SearchFilters(sources=["remotive"])), timeout=5)
    (remotive,) = again["sources"]
    assert remotive["status"] == "rate_limited" and routes["remotive"].call_count == 1
    attempts = ready.conn.execute(
        "SELECT kind, status FROM source_fetches WHERE source = 'remotive' ORDER BY id"
    )
    assert [tuple(row) for row in attempts] == [("request", "500"), ("fetch", "failed")]


@respx.mock
async def test_changes_nobody_made_are_listed_once_in_the_next_search(ready):
    mock_sources(respx.mock)
    with ready.conn:
        write_preference(ready.conn, "markets", ["it"], "migration", ["Milano"])
    first = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    assert [(c["field"], c["after"], c["undo"][:12]) for c in first["changes"]] == [
        ("markets", ["it"], "undo_change ")
    ]
    assert (await search_jobs(ready, SearchFilters(sources=["adzuna"])))["changes"] == []


@respx.mock
async def test_rows_show_disagreement_and_whole_salaries(ready):
    mock_sources(respx.mock)
    ready.conn.execute("UPDATE jobs SET disagree = NULL")
    await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    with ready.conn:
        ready.conn.execute("""UPDATE jobs SET disagree = '["remote"]'""")
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    row = next(job for job in result["jobs"] if job["salary"])
    assert "sources disagree: remote" in row["flags"]
    assert ".0" not in row["salary"]


async def test_an_unknown_role_family_filter_is_refused(ready):
    with pytest.raises(SettingError, match="unknown role_families"):
        await search_jobs(ready, SearchFilters(role_families=["backnd"]))


def test_place_names_match_whole_words_only():
    filters = SearchFilters(locations=["rome", "roma"])
    judge = Judge(filters, [], {"it"}, None, set(), set(), date.today())
    job = {"id": 1, "title": "x", "remote": "onsite", "salary_min": None, "salary_max": None,
           "currency": None, "hiring_region": None, "posted_at": None, "disagree": []}  # fmt: skip
    assert judge.verdict(job | {"location": "Bologna, Emilia-Romagna"})[0] == "outside your locations"
    assert judge.verdict(job | {"location": "Roma, Lazio"})[0] is None


@respx.mock
async def test_cached_sources_still_report_approximate_filters_and_any_is_no_filter(ready):
    mock_sources(respx.mock)
    await search_jobs(ready, SearchFilters(sources=["remotive"]))
    again = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    (remotive,) = again["sources"]
    assert remotive["status"] == "cached" and "locations" in remotive["approximate"]
    assert "remote" not in remotive["approximate"]  # the ready profile's remote is "any"
