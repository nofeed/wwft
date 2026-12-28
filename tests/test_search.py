import asyncio
import json
import logging
import time
from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
import respx
from mcp import Client
from support.fake_source import FakeSource, register_sources
from support.rules import judge as _judge
from support.source_mocks import fixture, mock_sources
from support.stored import save_job

import wwft.search as search
from wwft import embeddings, server
from wwft.budget import record_fetch
from wwft.db import set_notice
from wwft.extraction import Extraction, extract
from wwft.extraction.models import SpokenLanguage, Stated
from wwft.extraction.region import region_restrictions
from wwft.jobs import save_listings, short_day
from wwft.messages import Message
from wwft.onboarding import work_rights_from_locations
from wwft.packs import all_families, load_pack, load_packs
from wwft.search import AD_TEXT_UNAVAILABLE, NO_COVERAGE, SearchFilters, plan, search_jobs
from wwft.server import build_server
from wwft.settings import (
    SettingError,
    active_packs,
    current,
    mark_setup_complete,
    parse_text,
    set_setting,
    write_preference,
)
from wwft.sources import Country, Job
from wwft.sources.adzuna import Adzuna
from wwft.sources.lever import Lever
from wwft.sources.remotive import Remotive


def _plan(store):
    return plan(store, active_packs(store.conn))


def _by_title(result):
    return {(job["title"], job["company"]): job for job in result["jobs"]}


ADZUNA_NOT_CHECKED = AD_TEXT_UNAVAILABLE.format(source="Adzuna")


@respx.mock
async def test_one_search_merges_every_source_and_explains_what_it_set_aside(ready):
    mock_sources(respx.mock)
    result = await search_jobs(ready, SearchFilters())
    statuses = {(s["source"], s["scope"]): (s["status"], s.get("count")) for s in result["sources"]}
    assert statuses == {
        ("adzuna", "it"): ("fetched", 6),
        ("adzuna", "it:remote"): ("fetched", 6),
        ("arbeitnow", "remote"): ("fetched", 2),
        ("lever", "prima"): ("fetched", 1),
        ("lever", "musixmatch"): ("fetched", 0),
        ("remotive", "remote"): ("fetched", 3),
    } | {
        (c.ats, c.slug): ("fetched", 0)
        for c in load_pack("it").companies
        if c.slug not in ("prima", "musixmatch")
    }
    assert result["set_aside"] == {
        "other role family": 1,
        "outside your locations": 1,
        'hires in United States ("USA Only")': 1,
    }
    assert result["applied_preferences"] == {
        "role_families": ["backend", "platform"],
        "locations": ["Milano"],
        "remote": "any",
        "salary_floor": {"amount": 45000, "currency": "EUR"},
    }
    jobs = _by_title(result)
    assert result["total"] == len(jobs) == 8
    groups = [job["verification_category"] for job in result["jobs"]]
    assert groups == ["Verified by ATS API"] + ["Unverifiable"] * 7  # grouped by category, strongest first
    scores = [job["score"] for job in result["jobs"][1:]]
    assert scores == sorted(scores, reverse=True)
    assert result["ranking"] == {
        "model": embeddings.OFF,
        "semantic": "off",
        "weights": "ranking.weights.remote",
    }
    merged = jobs[("Senior Backend Engineer", "Prima Assicurazioni")]
    assert [s["name"] for s in merged["sources"]] == ["Lever", "found via Adzuna"]
    assert merged["employer_confidence"] == "confirmed"
    assert merged["salary"] == "55000-70000 EUR per year"
    pointer_row = jobs[("Sviluppatore Backend", "Delta Srl")]
    assert pointer_row["employer_confidence"] == "likely: Delta Srl"
    assert "as posted on Adzuna" in pointer_row["verification_explanation"]
    assert merged["date"] == "created on Lever 2025-11-24"
    assert jobs[("Software Engineer", "Epsilon")]["flags"] == [ADZUNA_NOT_CHECKED, "role family unclear"]
    assert ADZUNA_NOT_CHECKED not in merged["flags"]  # the Lever copy brings the ad text
    pointer = jobs[
        ("Sviluppatore Backend", "Delta Srl")
    ]  # Adzuna pay below the floor is shown, never compared
    assert pointer["salary"] == "Pay on Adzuna: 25000 - 30000 (unit not stated, open the ad to check)"
    assert jobs[("Platform Engineer", "Nowhere Inc")]["flags"] == []  # no region stated: shown as is
    assert jobs[("Backend Developer", "Berlin GmbH")]["flags"] == []
    assert jobs[("Backend Engineer", "RemoteCo")]["flags"] == []
    assert all(job["sources"][0]["url"].startswith("https://") for job in result["jobs"])
    assert "approximate_filters" in result and "locations" in result["approximate_filters"]


@respx.mock
async def test_jooble_runs_only_with_its_key_and_within_its_daily_budget(ready):
    routes = mock_sources(respx.mock)
    result = await search_jobs(ready, SearchFilters())
    assert routes["jooble"].call_count == 0
    assert not any(s["source"] == "jooble" for s in result["sources"])
    set_setting(ready, "sources.jooble.key", "test-key", "user")
    results = [await search_jobs(ready, SearchFilters()) for _ in range(2)]
    statuses = [s["status"] for result in results for s in result["sources"] if s["source"] == "jooble"]
    assert statuses == ["fetched", "rate_limited"] and routes["jooble"].call_count == 1
    jooble = next(job for job in results[0]["jobs"] if job["title"] == "Sviluppatore Backend Python")
    assert jooble["flags"][0] == AD_TEXT_UNAVAILABLE.format(source="Jooble")


@respx.mock
async def test_feeds_are_served_from_the_cache_on_the_next_search(ready):
    routes = mock_sources(respx.mock)
    await search_jobs(ready, SearchFilters())
    again = await search_jobs(ready, SearchFilters())
    statuses = {(s["source"], s["scope"]): s["status"] for s in again["sources"]}
    assert statuses[("remotive", "remote")] == "cached"
    assert statuses[("lever", "prima")] == "cached"
    assert statuses[("adzuna", "it")] == "fetched"
    assert statuses[("adzuna", "it:remote")] == "fetched"  # the remote call is never cached
    assert routes["remotive"].call_count == 1
    assert routes["adzuna"].call_count == 4
    assert again["total"] == 8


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
async def test_a_source_out_of_time_keeps_the_pages_it_fetched(ready, monkeypatch):
    routes = mock_sources(respx.mock)
    set_setting(ready, "sources.disabled", ["adzuna:it:remote"], "user")
    set_setting(ready, "sources.adzuna.max_locations_per_search", 5, "user")
    monkeypatch.setattr(search, "SOURCE_TOTAL_SECONDS", 0.1)

    async def slow(request):
        await asyncio.sleep(0.3)
        return httpx.Response(200, json=fixture("adzuna_it.json"))

    routes["adzuna"].mock(side_effect=slow)
    where = ["Milano", "Torino", "Roma", "Napoli", "Bologna"]
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"], locations=where))
    (adzuna,) = result["sources"]
    assert (adzuna["status"], adzuna["count"]) == ("partial", 6)
    assert routes["adzuna"].call_count == 1
    assert adzuna["note"] == "partial: rate limit"
    assert result["jobs"]


@respx.mock
async def test_a_request_that_times_out_does_not_use_up_the_budget(ready, monkeypatch):
    routes = mock_sources(respx.mock)
    monkeypatch.setattr(search, "SOURCE_TIMEOUT_SECONDS", 0.05)

    async def slow(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json={"jobs": []})

    routes["remotive"].mock(side_effect=slow)
    first = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    assert (first["sources"][0]["status"], first["sources"][0]["error"]) == ("failed", "TimeoutError")
    routes["remotive"].respond(json=fixture("remotive.json"))
    again = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    assert again["sources"][0]["status"] == "fetched"


@respx.mock
async def test_explicit_filters_win_over_preferences(ready):
    mock_sources(respx.mock)
    result = await search_jobs(ready, SearchFilters(query="python", remote="remote", locations=[]))
    assert result["applied_preferences"] == {
        "role_families": ["backend", "platform"],
        "salary_floor": {"amount": 45000, "currency": "EUR"},
    }
    assert result["set_aside"]["does not match the query"] >= 1
    # The Adzuna job is hybrid by its wording ("ibrido"), which is measured (R2): it is set aside too.
    assert result["set_aside"]["not remote"] == 2


@respx.mock
async def test_a_query_the_source_applied_is_not_applied_again(ready):
    mock_sources(respx.mock)
    result = await search_jobs(ready, SearchFilters(query="ruby kubernetes"))
    shown = _by_title(result)
    assert ("Senior Backend Engineer, ibrido", "Acme Italia") in shown
    assert ("Software Engineer", "Epsilon") in shown
    assert ("Backend Engineer", "RemoteCo") not in shown  # Remotive gets no query: still matched here
    assert result["set_aside"]["does not match the query"] >= 1


class _ScopedSource(FakeSource):
    async def search(self, query):
        return [
            {
                "id": 1 if query.locations else 2,
                "title": "Backend Engineer" if query.locations else "Platform Engineer",
            }
        ]


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ((frozenset(), frozenset({"query"})), ({"Backend Engineer", "Platform Engineer"}, None)),
        ((frozenset({"query"}), frozenset()), (set(), 2)),
    ],
)
@respx.mock
async def test_the_query_is_judged_by_the_filters_of_the_scope_searched(
    ready, monkeypatch, declared, expected
):
    register_sources(monkeypatch, ("fake", f"{__name__}:_ScopedSource"))
    adapter_filters, country_filters = declared
    info = replace(
        FakeSource.info,
        countries={"it": Country("EUR", country_filters)},
        remote_per_country=True,
        supported_filters=adapter_filters,
    )
    monkeypatch.setattr(_ScopedSource, "info", info)
    set_setting(ready, "sources.enabled", ["fake"], "user")
    result = await search_jobs(ready, SearchFilters(query="kubernetes", sources=["fake"]))
    assert {r["scope"] for r in result["sources"]} == {"it", "it:remote"}
    shown, set_aside = expected
    assert {job["title"] for job in result["jobs"]} == shown
    assert result["set_aside"].get("does not match the query") == set_aside


@respx.mock
async def test_a_job_from_a_querying_and_a_non_querying_source_is_shown(ready):
    mock_sources(respx.mock)
    result = await search_jobs(ready, SearchFilters(query="ruby kubernetes"))
    merged = _by_title(result)[("Senior Backend Engineer", "Prima Assicurazioni")]
    assert [s["name"] for s in merged["sources"]] == ["Lever", "found via Adzuna"]


@respx.mock
async def test_paging_reads_the_stored_results(ready):
    routes = mock_sources(respx.mock)
    first = await search_jobs(ready, SearchFilters(limit=5))
    calls = routes["adzuna"].call_count
    second = await search_jobs(ready, SearchFilters(limit=5, cursor=first["next_cursor"]))
    assert (len(first["jobs"]), len(second["jobs"]), second["next_cursor"], second["total"]) == (
        5,
        3,
        None,
        8,
    )
    assert {j["id"] for j in first["jobs"]}.isdisjoint({j["id"] for j in second["jobs"]})
    assert routes["adzuna"].call_count == calls
    set_setting(ready, "search.page_cache_minutes", 1, "user")
    ready.conn.execute("UPDATE search_pages SET created_at = '2000-01-01T00:00:00+00:00'")
    with pytest.raises(SettingError, match="run the search again"):
        await search_jobs(ready, SearchFilters(cursor=first["next_cursor"]))
    await search_jobs(ready, SearchFilters(sources=["remotive"]))
    assert ready.conn.execute("SELECT count(*) FROM search_pages").fetchone()[0] == 1
    for made_up in ("-3", f"{first['next_cursor'].split(':')[0]}:x"):
        with pytest.raises(SettingError, match="run the search again"):
            await search_jobs(ready, SearchFilters(cursor=made_up))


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
    assert states[("remote", "remotive")] == "remote market is off: set remote to anything but onsite"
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


def test_a_plugin_that_does_not_load_is_listed_off_with_its_reason(in_italy, monkeypatch):
    register_sources(
        monkeypatch, ("bad", "support.bad_plugin:Bad"), ("fake", "support.fake_source:FakeSource")
    )
    _, groups = _plan(in_italy)
    states = _states(groups)
    assert states[(NO_COVERAGE, "support.bad_plugin:Bad")].startswith(
        "off: not loaded, bad: a source that applies the query"
    )
    assert (NO_COVERAGE, "fake") in states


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
    set_setting(ready, "sources.disabled", ["adzuna:it:remote"], "user")  # located calls only
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"], remote="hybrid"))
    adzuna = result["sources"][0]
    assert adzuna["approximate"] == ["remote", "role_families", "salary_min"]
    assert result["approximate_filters"] == ["remote", "role_families", "salary_min"]
    assert routes["adzuna"].calls.last.request.url.params["where"] == "Milano"
    tagged = ready.conn.execute("SELECT remote, remote_evidence FROM jobs WHERE remote_evidence IS NOT NULL")
    assert {tuple(row) for row in tagged} == {("hybrid", '["ibrido"]')}


@respx.mock
@pytest.mark.parametrize(
    ("where", "sent", "approximate"),
    [
        (
            ["Milan", "Torino", "Roma"],
            ["Milano", "Torino", None],
            ["locations", "role_families", "salary_min"],
        ),
        (["Milan", "Milano, Italia", "MILANO"], ["Milano"], ["role_families", "salary_min"]),
        ([" ", "Italia"], [None], ["role_families", "salary_min"]),
        (["Paris", "paris"], ["paris"], ["role_families", "salary_min"]),
    ],
)
async def test_adzuna_gets_one_call_per_place_up_to_the_cap(ready, where, sent, approximate):
    routes = mock_sources(respx.mock)
    set_setting(ready, "sources.disabled", ["adzuna:it:remote"], "user")  # located calls only
    set_setting(ready, "sources.adzuna.max_locations_per_search", 2, "user")
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"], locations=where))
    assert [call.request.url.params.get("where") for call in routes["adzuna"].calls] == sent
    assert result["sources"][0]["approximate"] == approximate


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
    set_setting(ready, "sources.disabled", ["adzuna:it:remote"], "user")  # located calls only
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
    assert [t.scope for t in tasks if t.adapter.info.id == "lever"] == ["prima", "musixmatch", "elty", "acme"]


def _judged(judge, job):
    """The verdict as the user reads it."""
    reasons, flags = judge.verdict({"extraction": Extraction(), "remote_evidence": []} | job)
    return (reasons[0].render() if reasons else None), [flag.render() for flag in flags]


def _extracted(extraction):
    """A job the judge reads only for its extraction."""
    return {"id": 1, "title": "x", "remote": "onsite", "location": "Milano", "disagree": [], "listings": [],
            "salary_min": None, "salary_max": None, "description": "x", "extraction": extraction}  # fmt: skip


async def test_candidates_come_newest_first_by_age_a_job_with_no_stated_date_included(store):
    for title, posted, seen in (
        ("A", date(2026, 11, 1), "04"),
        ("B", None, "03"),
        ("C", date(2026, 12, 2), "04"),
    ):
        job = Job(
            source="remotive",
            source_id=title,
            url=f"https://r.example/{title}",
            title=title,
            posted_at=posted,
        )
        save_job(store, Remotive.info, job, f"2026-12-{seen}T08:00:00+00:00")
    ctx = SimpleNamespace(store=store, ids={1, 2, 3})
    assert [c.job["title"] for c in await search._normalise([], ctx)] == ["B", "C", "A"]


@pytest.mark.parametrize(
    ("value", "flags"),
    [
        ("l68", ['reserved for the protected categories (L. 68/99): "L. 68/99"']),
        ("l68_art1", ['reserved for the protected categories (L. 68/99): "L. 68/99"']),
        ("l68_art18", ['reserved for the protected categories (L. 68/99): "L. 68/99"']),
        ("open_also", []),
    ],
)
def test_a_reserved_post_is_flagged_never_set_aside(value, flags):
    reserved = Extraction(reserved_category=Stated(value=value, quote="L. 68/99", confidence=0.9))
    assert _judged(_judge(SearchFilters()), _extracted(reserved)) == (None, flags)


def test_an_evergreen_post_is_flagged_never_set_aside():
    evergreen = Extraction(evergreen=Stated(value=True, quote="Candidatura spontanea", confidence=0.9))
    reasons, flags = _judge(SearchFilters()).verdict(_extracted(evergreen))
    assert reasons == [] and [flag.code for flag in flags] == ["job.evergreen"]
    assert flags[0].render() == 'open application, not a specific vacancy: "Candidatura spontanea"'


NOT_NEEDED = SpokenLanguage(
    quote="Italian is not required", confidence=0.8, language="Italian", required="optional"
)


@pytest.mark.parametrize(
    ("change", "flagged"),
    [
        ({}, True),
        ({"remote": "hybrid"}, True),
        ({"country": None, "location": "Milano"}, True),
        ({"remote": "remote"}, False),
        ({"country": "DE"}, False),
        ({"description": ""}, False),
        ({"extraction": Extraction(spoken_languages=[NOT_NEEDED])}, False),
    ],
)
def test_an_onsite_job_in_italy_stating_no_language_is_flagged_never_set_aside(change, flagged):
    judge = replace(_judge(SearchFilters()), implied_languages={"IT": ["it"]})
    job = {"id": 1, "title": "x", "remote": "onsite", "location": "Roma", "country": "IT", "disagree": [],
           "listings": [], "salary_min": None, "salary_max": None, "description": "x"}  # fmt: skip
    flags = ["Italian likely required, not stated"] if flagged else []
    assert _judged(judge, job | change) == (None, flags)


def test_practical_requirements_are_flagged_with_their_quote_never_set_aside():
    found = Extraction(
        practical=[Stated(value="driving_licence", quote="Patente B", confidence=0.9)],
        certificates=[Stated(value="HACCP", quote="HACCP", confidence=0.9)],
    )
    job = {"id": 1, "title": "x", "remote": "onsite", "location": "Milano", "disagree": [], "listings": [],
           "salary_min": None, "salary_max": None, "description": "x", "extraction": found}  # fmt: skip
    assert _judged(_judge(SearchFilters()), job) == (
        None, ['asks for a driving licence: "Patente B"', 'asks for HACCP: "HACCP"']
    )  # fmt: skip


def test_compliance_issues_are_flagged_never_set_aside():
    issues = [
        Stated(value="photo", quote="CV con foto", confidence=0.9),
        Stated(value="asks_candidate_to_pay", quote="quota di iscrizione", confidence=0.9),
    ]
    job = {"id": 1, "title": "x", "remote": "onsite", "location": "Milano", "disagree": [], "listings": [],
           "salary_min": None, "salary_max": None, "description": "x",
           "extraction": Extraction(compliance=issues)}  # fmt: skip
    reasons, flags = _judge(SearchFilters()).verdict(job)
    assert reasons == []
    assert [(flag.code, flag.render()) for flag in flags] == [
        ("job.may_not_comply", 'may not comply with employment law: "CV con foto"'),
        (
            "job.asks_candidate_to_pay",
            'asks the candidate to pay, a common sign of a scam: "quota di iscrizione"',
        ),
    ]


def test_age_and_work_mode_checks():
    judge = _judge(SearchFilters(posted_within_days=7, remote="hybrid"))
    today = date.today().isoformat()
    old = (date.today() - timedelta(days=30)).isoformat()
    job = {"id": 1, "title": "x", "remote": "onsite", "location": "Milano", "salary_min": None,
           "salary_max": None, "currency": None, "hiring_region": None, "disagree": [], "description": "x",
           "listings": [], "first_seen_at": f"{today}T08:00:00+00:00", "updated_at": None}  # fmt: skip
    assert _judged(judge, job | {"posted_at": today}) == ("not hybrid or remote", [])
    assert _judged(judge, job | {"posted_at": old, "remote": "remote"}) == ("more than 7 days old", [])
    first_seen_long_ago = {"posted_at": None, "remote": "remote", "first_seen_at": f"{old}T08:00:00+00:00"}
    assert _judged(judge, job | first_seen_long_ago) == ("more than 7 days old", [])
    assert _judged(judge, job | first_seen_long_ago | {"posted_at": today}) == ("more than 7 days old", [])
    week = (date.today() - timedelta(days=7)).isoformat()
    assert _judged(judge, job | {"posted_at": week, "remote": "remote"}) == (None, [])
    assert _judged(judge, job | {"posted_at": None, "remote": "unknown", "location": None}) == (
        None, ["work mode not stated"],
    )  # fmt: skip


def _work_job(mode):
    return {"id": 1, "title": "x", "remote": mode, "location": None, "salary_min": None,
            "salary_max": None, "currency": None, "hiring_region": None, "disagree": [], "description": "x",
            "listings": [], "posted_at": None}  # fmt: skip


@pytest.mark.parametrize(
    ("wanted", "mode", "verdict"),
    [
        ("onsite", "remote", ("not hybrid or onsite", [])),
        ("onsite", "hybrid", (None, [])),
        ("onsite", "onsite", (None, [])),
        ("onsite", "unknown", (None, ["work mode not stated"])),
        ("remote", "hybrid", ("not remote", [])),
        ("remote", "remote", (None, [])),
        # A mode the source states (Lever workplaceType, Workable telecommuting) acts.
        ("hybrid", "onsite", ("not hybrid or remote", [])),
        ("remote", "onsite", ("not remote", [])),
        ("hybrid", "remote", (None, [])),
    ],
)
def test_work_mode_filter_per_setting(wanted, mode, verdict):
    assert _judged(_judge(SearchFilters(remote=wanted)), _work_job(mode)) == verdict


@pytest.mark.parametrize(
    ("wanted", "mode", "verdict"),
    [
        ("remote", "onsite", (None, ["not remote"])),
        ("remote", "hybrid", ("not remote", [])),
        ("onsite", "remote", ("not hybrid or onsite", [])),
    ],
)
def test_a_work_mode_read_from_wording_acts_only_once_measured(wanted, mode, verdict):
    """R2: on site is not labelled, so read from wording it only flags."""
    job = _work_job(mode) | {"remote_evidence": ["x"]}
    assert _judged(_judge(SearchFilters(remote=wanted)), job) == verdict


@respx.mock
async def test_search_tools_over_mcp(ready):
    mock_sources(respx.mock)
    async with Client(build_server()) as client:
        found = (await client.call_tool("search_jobs", {})).structured_content
        job_id = found["jobs"][0]["id"]
        job = (await client.call_tool("get_job", {"job_id": job_id})).structured_content
        assert job["description"] and job["listings"][0]["url"].startswith("https://")
        assert "credit" not in job["listings"][0]
        assert found["jobs"][0]["date"] == job["dates"][0] and job["dates"][-1].startswith(
            "first seen by wwft"
        )
        missing = await client.call_tool("get_job", {"job_id": 99999})
        assert missing.is_error
        groups = (await client.call_tool("list_sources", {})).structured_content
        assert {row["source"] for rows in groups.values() for row in rows} == {
            "adzuna", "arbeitnow", "greenhouse", "jooble", "lever", "remotive", "workable",
        }  # fmt: skip
        assert {row["source"]: row["status"] for row in groups["it"]} == {
            "adzuna": "active", "jooble": "needs key: sources.jooble.key",
        }  # fmt: skip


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
async def test_a_source_credit_stands_next_to_each_of_its_links(ready, monkeypatch):
    monkeypatch.setattr(Adzuna, "info", replace(Adzuna.info, credit="Fonte: Adzuna Italia"))
    mock_sources(respx.mock)
    job = (await search_jobs(ready, SearchFilters(sources=["adzuna"])))["jobs"][0]
    assert [link["name"] for link in job["sources"]] == ["Fonte: Adzuna Italia"]
    assert [item["credit"] for item in server.get_job(job["id"])["listings"]] == ["Fonte: Adzuna Italia"]


@respx.mock
async def test_bad_records_are_skipped_counted_and_logged(ready, caplog):
    routes = mock_sources(respx.mock)
    set_setting(ready, "sources.disabled", ["adzuna:it:remote"], "user")  # located calls only
    body = fixture("adzuna_it.json")
    del body["results"][0]["redirect_url"]
    del body["results"][1]["id"]
    routes["adzuna"].respond(json=body)
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    (adzuna,) = result["sources"]
    assert (adzuna["status"], adzuna["count"], adzuna["skipped"]) == ("fetched", 4, {"KeyError": 2})
    first = body["results"][0]["id"]
    assert caplog.messages[-2:] == [
        f"adzuna: skipped record {first} (KeyError)",
        "adzuna: skipped record None (KeyError)",
    ]
    assert "Product Manager" not in caplog.text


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
    await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    paid = ready.conn.execute("SELECT id, dedupe_key, salary_min FROM jobs WHERE salary_min > 0").fetchone()
    other = Job(source="remotive", source_id="x", url="https://r.example/x", title="Dev",
                salary_min=paid["salary_min"] + 1000, currency="EUR", pay_period="unknown")  # fmt: skip
    save_listings(
        ready.conn, Remotive.info, [(paid["dedupe_key"], other)], "remote", "2026-12-04T00:00:00+00:00"
    )
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    row = next(job for job in result["jobs"] if job["id"] == paid["id"])
    assert "sources disagree: salary_min" in row["flags"]
    assert ".0" not in row["salary"] and "e+" not in row["salary"]
    low = f"{paid['salary_min'] + 1000:.0f}"  # the older Remotive listing's pay, named as its own
    assert row["salary"] == f"Pay on Remotive: {low} - ? (unit not stated, open the ad to check)"


@respx.mock
async def test_pay_with_no_unit_says_so_once_an_ats_copy_brings_the_ad_text(ready):
    mock_sources(respx.mock)
    await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    paid = ready.conn.execute("SELECT id, dedupe_key FROM jobs WHERE salary_min > 0").fetchone()
    ats = Job(source="lever", source_id="x", url="https://l.example/x", title="Dev",
              description="Senior backend engineer, Python and Django.")  # fmt: skip
    save_listings(ready.conn, Lever.info, [(paid["dedupe_key"], ats)], "it", "2026-12-04T00:00:00+00:00")
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    row = next(job for job in result["jobs"] if job["id"] == paid["id"])
    assert row["salary"].startswith("Pay on Adzuna: ") and "unit not stated" in row["salary"]


async def test_an_unknown_role_family_filter_is_refused(ready):
    with pytest.raises(SettingError, match="unknown role_families"):
        await search_jobs(ready, SearchFilters(role_families=["backnd"]))


def test_place_names_match_whole_words_only():
    judge = _judge(SearchFilters(locations=["rome", "roma"]))
    job = {"id": 1, "title": "x", "remote": "onsite", "salary_min": None, "salary_max": None,
           "currency": None, "hiring_region": None, "posted_at": None, "disagree": [], "description": "x",
           "listings": []}  # fmt: skip
    assert _judged(judge, job | {"location": "Bologna, Emilia-Romagna"})[0] == "outside your locations"
    assert _judged(judge, job | {"location": "Roma, Lazio"})[0] is None


@respx.mock
@pytest.mark.parametrize("where", [[" "], ["Italia"]])
async def test_a_blank_or_country_only_location_is_no_location_filter(ready, where):
    mock_sources(respx.mock)
    result = await search_jobs(ready, SearchFilters(sources=["remotive"], locations=where))
    assert "locations" not in result["approximate_filters"]


@respx.mock
async def test_cached_sources_still_report_approximate_filters_and_any_is_no_filter(ready):
    mock_sources(respx.mock)
    await search_jobs(ready, SearchFilters(sources=["remotive"]))
    again = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    (remotive,) = again["sources"]
    assert remotive["status"] == "cached" and "locations" in remotive["approximate"]
    assert "remote" not in remotive["approximate"]  # the ready profile's remote is "any"


@respx.mock
async def test_a_plugin_bug_before_the_fetch_fails_only_that_source(ready, monkeypatch, caplog):
    mock_sources(respx.mock)
    register_sources(
        monkeypatch, ("fake", "support.fake_source:FakeSource"), ("adzuna", "wwft.sources.adzuna:Adzuna")
    )
    broken = replace(FakeSource.info, countries={"it": Country("EUR")}, rate_limit_per_minute=0)
    monkeypatch.setattr(FakeSource, "info", broken)
    set_setting(ready, "sources.enabled", ["fake"], "user")
    result = await search_jobs(ready, SearchFilters())
    statuses = {r["source"]: (r["status"], r.get("error")) for r in result["sources"]}
    assert statuses == {"fake": ("failed", "ZeroDivisionError"), "adzuna": ("fetched", None)}
    assert "Traceback" in caplog.text


@respx.mock
async def test_a_request_refused_mid_fetch_saves_nothing(ready):
    """Both boards pass the budget check before either sends; the second is refused when it sends."""
    routes = mock_sources(respx.mock)
    set_setting(ready, "sources.rate_limits", {"lever": 1}, "user")
    result = await search_jobs(ready, SearchFilters(sources=["lever"]))
    reports = {r["scope"]: r for r in result["sources"]}
    assert (reports["prima"]["status"], reports["musixmatch"]["status"]) == ("fetched", "rate_limited")
    assert reports["musixmatch"]["note"].endswith("nothing saved")
    assert routes["lever_musixmatch"].call_count == 0


@respx.mock
async def test_adzuna_keeps_what_it_fetched_when_the_budget_runs_out(ready):
    routes = mock_sources(respx.mock)
    set_setting(ready, "sources.disabled", ["adzuna:it:remote"], "user")  # located calls only
    set_setting(ready, "sources.rate_limits", {"adzuna": 1}, "user")
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"], locations=["Milano", "Roma"]))
    (adzuna,) = result["sources"]
    assert (adzuna["status"], adzuna["count"], routes["adzuna"].call_count) == ("partial", 6, 1)


@respx.mock
async def test_a_network_error_is_logged_with_its_type(ready):
    respx.get("https://remotive.com/api/remote-jobs").mock(side_effect=httpx.ConnectError("down"))
    result = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    assert result["sources"][0] | {"scope": None} == {
        "source": "remotive", "scope": None, "status": "failed", "error": "ConnectError",
    }  # fmt: skip
    sent = ready.conn.execute("SELECT status FROM source_fetches WHERE kind = 'request'").fetchone()
    assert sent["status"] == "ConnectError"


def _age_fetches(store, hours, status="ok"):
    at = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    with store.conn:
        store.conn.execute("UPDATE source_fetches SET at = ?, status = ? WHERE kind = 'fetch'", (at, status))
        store.conn.execute("UPDATE job_sources SET last_seen_at = ?", (at,))
    return at


@pytest.mark.parametrize("fetched", ["ok", "partial"])
@pytest.mark.parametrize(
    ("answer", "per_minute", "status"),
    [(500, 1000, "failed"), (429, 1000, "rate_limited"), (500, 1, "rate_limited")],
)
@respx.mock
async def test_a_feed_that_fails_shows_no_jobs_fetched_over_a_day_ago(
    ready, fetched, answer, per_minute, status
):
    routes = mock_sources(respx.mock)
    first = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    _age_fetches(ready, hours=25, status=fetched)
    routes["remotive"].mock(side_effect=None, return_value=httpx.Response(answer))
    set_setting(ready, "sources.rate_limits", {"remotive": per_minute}, "user")
    assert first["total"] > 0
    for _ in range(2):  # a failed fetch doesn't make the old jobs recent
        again = await search_jobs(ready, SearchFilters(sources=["remotive"]))
        assert again["total"] == 0 and "served" not in again["sources"][0]
        assert again["sources"][0]["status"] in (status, "rate_limited")


@respx.mock
async def test_a_partial_fetch_newer_than_a_complete_one_is_said_to_be_partial(ready):
    mock_sources(respx.mock)
    await search_jobs(ready, SearchFilters(sources=["remotive"]))
    _age_fetches(ready, hours=20, status="partial")
    record_fetch(
        ready.conn, "remotive", "remote", "ok", (datetime.now(UTC) - timedelta(hours=22)).isoformat()
    )
    set_setting(ready, "sources.rate_limits", {"remotive": 1}, "user")
    again = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    assert (again["sources"][0]["served"], again["sources"][0]["partial"]) == (
        "stored",
        "partial: rate limit",
    )


@respx.mock
async def test_a_rate_limited_feed_serves_its_last_complete_fetch(ready):
    mock_sources(respx.mock)
    first = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    cached = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    assert cached["sources"][0]["status"] == "cached" and not any("fetched" in job for job in cached["jobs"])
    fetched_at = _age_fetches(ready, hours=23)
    set_setting(ready, "sources.rate_limits", {"remotive": 1}, "user")
    again = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    (remotive,) = again["sources"]
    assert (remotive["status"], remotive["served"], again["total"]) == (
        "rate_limited",
        "stored",
        first["total"],
    )
    assert remotive["note"].startswith("rate limited until") and "locations" in remotive["approximate"]
    assert {job["fetched"] for job in again["jobs"]} == {short_day(fetched_at)}
    assert not any("fetched" in job for job in first["jobs"])


@pytest.mark.parametrize(
    ("answer", "status", "said"),
    [
        (500, "failed", {"error": "HTTPStatusError 500"}),
        (429, "rate_limited", {"note": "rate limited until"}),
    ],
)
@respx.mock
async def test_a_feed_that_fails_still_shows_its_stored_jobs_with_when_they_were_fetched(
    ready, answer, status, said
):
    routes = mock_sources(respx.mock)
    first = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    fetched_at = _age_fetches(ready, hours=23)
    later = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    with ready.conn:
        ready.conn.execute(  # a second listing of one job, seen later: the newest date wins
            "INSERT INTO job_sources (job_id, source, source_id, scope, url, posted_at, raw, fields, ats, "
            "first_seen_at, last_seen_at) SELECT job_id, source, source_id || '-again', scope, url, "
            "posted_at, raw, fields, ats, first_seen_at, ? FROM job_sources ORDER BY id LIMIT 1",
            (later,),
        )
        twice = ready.conn.execute("SELECT min(job_id) FROM job_sources").fetchone()[0]
    routes["remotive"].mock(side_effect=None, return_value=httpx.Response(answer))
    set_setting(ready, "sources.rate_limits", {"remotive": 1000}, "user")
    again = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    (remotive,) = again["sources"]
    assert (remotive["status"], remotive["served"]) == (status, "stored")
    assert all(remotive[key].startswith(text) for key, text in said.items())
    assert "locations" in remotive["approximate"]
    assert again["total"] == first["total"] > 0
    dates = {job["id"]: job["fetched"] for job in again["jobs"]}
    assert dates.pop(twice) == short_day(later) and set(dates.values()) == {short_day(fetched_at)}


@respx.mock
async def test_a_rate_limited_feed_with_only_a_partial_fetch_shows_that_fetch(ready):
    mock_sources(respx.mock)
    first = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    fetched_at = _age_fetches(ready, hours=23, status="partial")
    set_setting(ready, "sources.rate_limits", {"remotive": 1}, "user")
    again = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    (remotive,) = again["sources"]
    assert remotive.keys() == {
        "source",
        "scope",
        "status",
        "until",
        "note",
        "approximate",
        "served",
        "partial",
    }
    assert (remotive["status"], remotive["served"], remotive["partial"]) == (
        "rate_limited", "stored", "partial: rate limit",
    )  # fmt: skip
    assert again["total"] == first["total"] > 0
    assert {job["fetched"] for job in again["jobs"]} == {short_day(fetched_at)}


@respx.mock
async def test_a_source_without_a_feed_shows_nothing_stored_when_its_fetch_fails(ready):
    routes = mock_sources(respx.mock)
    first = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    routes["adzuna"].respond(500)
    again = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    assert first["total"] > 0 and again["total"] == 0
    assert {report["status"] for report in again["sources"]} == {"failed"}
    assert not any("served" in report for report in again["sources"])


@respx.mock
async def test_a_stale_saved_role_family_is_skipped(ready):
    mock_sources(respx.mock)
    with ready.conn:
        write_preference(ready.conn, "role_families", ["backend", "gone"], "user", None)
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    assert result["sources"][0]["status"] == "fetched"


def _remote_job(region):
    return {"id": 1, "title": "x", "remote": "remote", "location": None, "salary_min": None,
            "salary_max": None, "currency": None, "hiring_region": region, "posted_at": None,
            "disagree": [], "description": "x",
            "listings": [{"scope": "x", "fields": {"hiring_region": region}}]}  # fmt: skip


@pytest.mark.parametrize(
    ("region", "verdict"),
    [
        (None, (None, [])),
        ("Worldwide", (None, [])),
        ("EU", (None, [])),
        ("Germany", ('hires in Germany: "Germany"', [])),  # inside your EU rights, outside your markets
        ("US only", ('hires in United States: "US only"', [])),
        ("LATAM", ('region restricted: "LATAM"', [])),
        ("Narnia", (None, ['hiring region not recognised: "Narnia"'])),  # neither passed nor set aside
    ],
)
def test_a_remote_job_is_set_aside_only_when_its_region_excludes_you(region, verdict):
    judge = _judge(SearchFilters(), ["eu"])
    assert _judged(judge, _remote_job(region)) == verdict
    assert _judged(judge, _remote_job(region) | {"remote": "hybrid"}) == (None, [])  # remote jobs only


def test_a_job_is_open_when_any_listing_is_open_to_you():
    judge = _judge(SearchFilters(), ["eu"])
    job = _remote_job("US only") | {"listings": [{"fields": {"hiring_region": r}} for r in ("US only", "EU")]}
    assert _judged(judge, job) == (None, [])
    both = [{"fields": {"hiring_region": r}} for r in ("US only", "Narnia")]
    assert _judged(judge, job | {"listings": both}) == ('hires in United States: "US only; Narnia"', [])
    stated = replace(judge, named_country="ignore")
    assert _judged(stated, job | {"listings": both}) == (None, ['hiring region not recognised: "Narnia"'])
    only_us = job | {"listings": [{"fields": {"hiring_region": "US only"}}] * 2}
    assert _judged(judge, only_us) == ('hires in United States: "US only"', [])


def test_every_stated_restriction_is_quoted():
    judge = _judge(SearchFilters(), ["eu"])
    job = _remote_job("US only") | {
        "listings": [{"fields": {"hiring_region": r}} for r in ("US only", "Canada only")]
    }
    assert _judged(judge, job) == (
        'hires in Canada, United States: "US only; Canada only"',
        [],
    )
    stated = replace(judge, named_country="ignore")
    assert _judged(stated, job) == ('region restricted: "US only; Canada only"', [])


@pytest.mark.parametrize(
    ("location", "flag"),
    [
        ("Remote / Hybrid", "remote, hybrid option"),
        ("Remote or London", "office option: London"),
        ("Remote", None),
    ],
)
def test_a_work_mode_note_is_shown_as_a_flag(location, flag):
    listings = [{"fields": {"location": location}}]
    job = _remote_job(None) | {"listings": listings}
    assert _judged(_judge(SearchFilters(), ["eu"]), job) == (None, [flag] if flag else [])


@pytest.mark.parametrize(
    ("zone", "local", "flags"),
    [
        (
            "USA, Canada, USA timezones",
            1,
            ['3 h of working-hour overlap with you: "USA, Canada, USA timezones"'],
        ),
        ("CET", 1, []),
        ("CET +/- 3h", -5, []),
        ("CET", -5, ['3 h of working-hour overlap with you: "CET"']),
        ("Poland time zones", 1, []),  # not recognised: no verdict
    ],
)
def test_a_stated_zone_far_from_yours_is_flagged_never_set_aside(zone, local, flags):
    judge = replace(_judge(SearchFilters(), ["eu"]), local_offset=local, min_overlap_hours=4)
    job = _remote_job(None) | {"listings": [{"scope": "x", "fields": {"stated_zone": zone}}]}
    assert _judged(judge, job) == (None, flags)
    assert _judged(judge, job | {"remote": "hybrid"}) == (None, [])  # remote jobs only
    assert _judged(replace(judge, min_overlap_hours=None), job) == (None, [])


def test_a_listing_with_no_region_does_not_outvote_one_that_restricts():
    judge = _judge(SearchFilters(), ["eu"])
    job = _remote_job("US only") | {"listings": [{"fields": {"hiring_region": r}} for r in (None, "US only")]}
    assert _judged(judge, job) == ('hires in United States: "US only"', [])
    assert _judged(judge, _remote_job(None) | {"listings": [{"fields": {}}]}) == (None, [])


def test_the_setting_off_sets_nothing_aside_but_still_flags():
    judge = _judge(SearchFilters(), ["eu"])
    judge.respect_regions = False
    assert _judged(judge, _remote_job("US only")) == (None, [])
    assert _judged(judge, _remote_job("Narnia")) == (None, ['hiring region not recognised: "Narnia"'])


def test_set_aside_wordings_are_grouped_under_one_reason():
    restricted = [
        Message.of("job.region_restricted", "region restricted", quote) for quote in ("USA only", "UK")
    ]
    other = Message.of("job.other_family", "other role family")
    reasons = Counter({restricted[0]: 2, restricted[1]: 1, other: 4})
    assert search._summary(reasons) == {'region restricted ("USA only" x2, "UK")': 3, "other role family": 4}


@respx.mock
async def test_with_region_restrictions_off_every_remote_job_is_shown(ready):
    mock_sources(respx.mock)
    set_setting(
        ready,
        "remote.respect_region_restrictions",
        parse_text("remote.respect_region_restrictions", "off"),
        "user",
    )
    result = await search_jobs(ready, SearchFilters())
    assert ("Backend Engineer", "USCo") in _by_title(result)
    assert not any(reason.startswith(("region", "hires in")) for reason in result["set_aside"])


@respx.mock
async def test_without_work_rights_nothing_is_set_aside_for_region(ready):
    mock_sources(respx.mock)
    set_setting(ready, "work_rights", None, "user")
    result = await search_jobs(ready, SearchFilters())
    assert not any(reason.startswith(("region", "hires in")) for reason in result["set_aside"])
    assert _by_title(result)[("Backend Engineer", "USCo")]["flags"] == []


def _located(*places, **fields):
    """A remote job whose listings each state a location and a country."""
    listings = [{"fields": {"location": where, "country": country} | fields} for where, country in places]
    return _remote_job(None) | {"listings": listings}


def _unrecognised(quote):
    return None, [f'hiring region not recognised: "{quote}"']


@pytest.mark.parametrize(
    ("location", "country", "verdict"),
    [
        ("Madrid", "ES", ('hires in Spain: "Madrid"', [])),
        ("London", "GB", ('hires in United Kingdom: "London"', [])),
        ("Remote", "ES", ("hires in Spain", [])),
        ("Madrid, Spain", None, ('hires in Spain: "Madrid, Spain"', [])),
        ("Remote, United Kingdom", None, ('hires in United Kingdom: "Remote, United Kingdom"', [])),
        ("Remote - California", None, ('hires in United States: "Remote - California"', [])),
        ("US-CA", None, ('hires in United States: "US-CA"', [])),
        ("USA only", None, ('hires in United States: "USA only"', [])),
        ("Madrid / Milan", "ES", (None, [])),
        ("Madrid · Milan", "ES", (None, [])),
        ("Remote, United States or Italy", None, (None, [])),
        ("Milano o Remoto", None, (None, [])),
        ("Remote Milan", "GB", ('hires in United Kingdom: "Remote Milan"', [])),
        ("Sesto San Giovanni", None, (None, [])),
        ("Lombardia", None, (None, [])),
        ("Rovereto sulla Luna", "IT", (None, [])),
        ("Rovereto sulla Luna", None, _unrecognised("Rovereto sulla Luna")),
        ("Berlin, Europe", "DE", (None, [])),
        ("Spain or EU", None, (None, [])),
        ("Madrid, LATAM", None, _unrecognised("Madrid, LATAM")),
        ("Spain, LATAM", None, ('region restricted: "Spain, LATAM"', [])),
        (
            "Remote US or Remote Canada",
            None,
            (
                'hires in Canada, United States: "Remote US or Remote Canada"',
                [],
            ),
        ),
        ("Monaco di Baviera", None, ('hires in Germany: "Monaco di Baviera"', [])),
        ("Jersey City, NJ", None, ('hires in United States: "Jersey City, NJ"', [])),
        ("Madrid - Milan", "ES", (None, [])),
        ("Greve in Chianti", None, (None, [])),
        ("Brianza", None, (None, [])),
        ("Italy (not UK)", None, (None, [])),
        ("Not Italy", None, _unrecognised("Not Italy")),
        ("Worldwide except Italy", None, _unrecognised("Worldwide except Italy")),
        ("Cologne, Germany", None, ('hires in Germany: "Cologne, Germany"', [])),
        ("Cologne (Germany)", None, ('hires in Germany: "Cologne (Germany)"', [])),
        ("Cologne - Germany", None, ('hires in Germany: "Cologne - Germany"', [])),
        ("Cologne, NRW, Germany", None, ('hires in Germany: "Cologne, NRW, Germany"', [])),
        ("Naples, FL, USA", "US", ('hires in United States: "Naples, FL, USA"', [])),
        ("London, UK · Milan", "GB", (None, [])),
        ("Milan / London, UK", "GB", (None, [])),
        ("Remote - not in Germany", None, _unrecognised("Remote - not in Germany")),
        ("Remote (not available in the US)", None, _unrecognised("Remote (not available in the US)")),
        ("Cologne", "DE", ('hires in Germany: "Cologne"', [])),
        ("Cologne, Germany / Milan", "DE", (None, [])),
        ("North America", None, ('region restricted: "North America"', [])),
        ("Europe (no UK)", None, _unrecognised("Europe (no UK)")),
        ("Berlin", None, _unrecognised("Berlin")),
        ("Remote (CA)", None, _unrecognised("Remote (CA)")),
        ("Omaha, NE", None, _unrecognised("Omaha, NE")),  # Ne is a town near Genova
        ("Berlin", "ZZ", _unrecognised("Berlin")),
        ("Remoto", None, (None, [])),
        ("Poste à distance", None, (None, [])),
        ("Work from home", None, (None, [])),
        ("Homeoffice", None, (None, [])),
        ("Remote (CET)", None, (None, [])),
        (None, None, (None, [])),
    ],
)
def test_a_remote_job_hires_where_its_location_says(location, country, verdict):
    judge = _judge(SearchFilters(), ["eu"])
    assert _judged(judge, _located((location, country))) == verdict
    assert _judged(judge, _located(("Remote", None), (location, country))) == verdict


@pytest.mark.parametrize(
    ("location", "verdict"),
    [
        ("USA only", ('hires in United States: "USA only"', [])),
        ("North America", ('region restricted: "North America"', [])),
        ("Worldwide", (None, [])),
    ],
)
def test_work_rights_abroad_do_not_open_a_job_you_would_move_for(location, verdict):
    assert _judged(_judge(SearchFilters(), ["eu", "us"]), _located((location, None))) == verdict


def test_a_region_needs_your_work_rights_too():
    job = _located(("EU", None))
    assert _judged(_judge(SearchFilters(), ["us"]), job) == ('region restricted: "EU"', [])


def test_ignoring_named_countries_reads_only_a_stated_region():
    judge = replace(_judge(SearchFilters(), ["eu"]), named_country="ignore")
    assert _judged(judge, _located(("London", "GB"))) == (None, [])
    assert _judged(judge, _located(("Remote - UK", "GB"), hiring_region="Remote - UK")) == (
        'region restricted: "Remote - UK"',
        [],
    )


@pytest.mark.parametrize(
    ("location", "wording", "verdict"),
    [
        ("Remote", "You must be based in Spain", ('hires in Spain: "must be based in Spain"', [])),
        ("Remote", "must be based in Milan", (None, [])),
        ("Remote", "LATAM only", (None, ['region restricted: "LATAM only"'])),
        ("Remote", "Location: Italy, Spain\nRight to work in Spain", (None, [])),
        ("Remote", "You must be based in LATAM", ('region restricted: "must be based in LATAM"', [])),
        ("Remote", "Location: Remote - LATAM", ('region restricted: "Location: Remote - LATAM"', [])),
        ("Madrid, Spain", "must be based in Italy", (None, [])),
        ("Madrid, Spain", "LATAM only", ('region restricted: "Madrid, Spain; LATAM only"', [])),
        ("Madrid, Spain", "must be based outside Italy", ('hires in Spain: "Madrid, Spain"', [])),
        ("Remote", "must be based in commuting distance", (None, [])),
    ],
)
def test_the_ads_wording_says_where_a_job_hires_too(location, wording, verdict):
    found = Extraction(region_restrictions=region_restrictions(wording))
    judge = _judge(SearchFilters(), ["eu"])
    assert _judged(judge, _located((location, None)) | {"extraction": found}) == verdict


def test_a_region_in_the_ads_text_opens_a_job_its_source_ties_to_a_country():
    found = Extraction(region_restrictions=region_restrictions("Location: EU"))
    judge = _judge(SearchFilters(), ["eu"])
    assert _judged(judge, _located(("Remote", "DE")) | {"extraction": found}) == (None, [])


def test_with_region_restrictions_off_a_named_country_is_shown():
    judge = replace(_judge(SearchFilters(), ["eu"]), respect_regions=False)
    assert _judged(judge, _located(("Madrid", "ES"))) == (None, [])


@respx.mock
@pytest.mark.parametrize(
    ("places", "country", "shown"),
    [
        (["Madrid"], "ES", False),
        (["Madrid", "Milan"], "ES", True),
        (["Heimarbeit"], None, True),
    ],
)
async def test_a_remote_lever_job_is_judged_by_every_location(ready, monkeypatch, places, country, shown):
    pack = load_pack("it")
    words = [*pack.remote_search_words, "Heimarbeit"]
    monkeypatch.setattr(
        search, "active_packs", lambda _: [pack.model_copy(update={"remote_search_words": words})]
    )
    routes = mock_sources(respx.mock)
    raw = fixture("lever_prima.json")[0] | {
        "workplaceType": "remote", "country": country, "salaryRange": None,
        "categories": {"location": places[0], "allLocations": places},
    }  # fmt: skip
    routes["lever_prima_eu"].respond(json=[raw])
    result = await search_jobs(ready, SearchFilters(sources=["lever"]))
    assert [job["flags"] for job in result["jobs"]] == ([[]] if shown else [])
    assert ('hires in Spain ("Madrid")' in result["set_aside"]) is not shown


@respx.mock
@pytest.mark.parametrize(("setting", "shown"), [("markets", False), ("ignore", True)])
async def test_a_named_country_outside_your_markets_follows_the_setting(ready, setting, shown):
    routes = mock_sources(respx.mock)
    body = fixture("remotive.json")
    germany = body["jobs"][1] | {
        "id": 299,
        "company_name": "GermanyCo",
        "candidate_required_location": "Germany",
    }
    routes["remotive"].respond(json=body | {"jobs": [*body["jobs"], germany]})
    set_setting(ready, "remote.named_country", setting, "user")
    result = await search_jobs(ready, SearchFilters())
    assert (("Backend Engineer", "GermanyCo") in _by_title(result)) is shown


@pytest.fixture
def in_cet(monkeypatch):
    monkeypatch.setenv("TZ", "CET-1")  # UTC+1 all year, whatever zone the machine is in
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@respx.mock
@pytest.mark.parametrize(
    ("settings", "flags"),
    [
        ({}, ['3 h of working-hour overlap with you: "USA, Canada, USA timezones"']),
        ({"remote.min_overlap_hours": "3"}, []),
        ({"remote.timezone_overlap_check": "off"}, []),
    ],
)
async def test_a_remotive_zone_is_checked_against_your_local_zone(ready, in_cet, settings, flags):
    routes = mock_sources(respx.mock)
    body = fixture("remotive.json")
    zoned = body["jobs"][1] | {
        "id": 298,
        "company_name": "ZoneCo",
        "candidate_required_location": "USA, Canada, USA timezones",
    }
    routes["remotive"].respond(json=body | {"jobs": [*body["jobs"], zoned]})
    for name, value in settings.items():
        set_setting(ready, name, parse_text(name, value), "user")
    result = await search_jobs(ready, SearchFilters())
    assert _by_title(result)[("Backend Engineer", "ZoneCo")]["flags"] == flags


@pytest.mark.parametrize("remote", ["hybrid", "any", None])
def test_only_an_onsite_seeker_skips_remote_only_sources(in_italy, remote):
    set_setting(in_italy, "remote", remote, "user")
    _, groups = _plan(in_italy)
    assert _states(groups)[("remote", "remotive")] == "active"


@respx.mock
@pytest.mark.parametrize(
    ("suggested", "hint"),
    [
        (["eu"], "Your locations suggest EU: wwft set work_rights EU"),
        ([], "Set it, for example: wwft set work_rights EU"),
    ],
)
async def test_the_work_rights_notice_shows_once_and_only_while_unset(ready, suggested, hint):
    mock_sources(respx.mock)
    set_setting(ready, "work_rights", None, "user")
    with ready.conn:
        set_notice(ready.conn, "work_rights.unset", suggested)
        set_notice(ready.conn, "jobs.merged", 2)
    first = await search_jobs(ready, SearchFilters(sources=["remotive"]))
    assert first["notices"] == [
        "2 duplicate jobs merged: names now match without accents",
        f"work_rights isn't set, so no remote job is set aside for region. {hint}",
    ]
    assert (await search_jobs(ready, SearchFilters(sources=["remotive"])))["notices"] == []
    with ready.conn:
        set_notice(ready.conn, "work_rights.unset", suggested)
    set_setting(ready, "work_rights", ["EU"], "user")
    assert (await search_jobs(ready, SearchFilters(sources=["remotive"])))["notices"] == []


def test_work_rights_are_proposed_from_a_country_a_location_names(store):
    set_setting(store, "locations", ["Milano", "Germany", "Norway"], "user")
    assert work_rights_from_locations(store.conn) == (["eu", "eea"], ["Milano", "Germany", "Norway"])
    set_setting(store, "work_rights", ["eu"], "user")
    assert work_rights_from_locations(store.conn) == ([], [])


def test_work_rights_and_switches_are_validated(store):
    assert set_setting(store, "work_rights", ["eu", "CH", "UK", "lu", "tr"], "user").value == [
        "eu", "ch", "gb", "lu", "tr",
    ]  # fmt: skip
    assert (
        current(store.conn, "remote.respect_region_restrictions"),
        current(store.conn, "remote.timezone_overlap_check"),
    ) == (True, True)
    with pytest.raises(SettingError, match="unknown country or bloc 'mars'"):
        set_setting(store, "work_rights", ["mars"], "user")
    assert set_setting(store, "remote.timezone_overlap_check", "off", "user").value is False
    with pytest.raises(SettingError, match="invalid value for remote.respect_region_restrictions"):
        set_setting(store, "remote.respect_region_restrictions", "maybe", "user")
    coverage = parse_text("remote.region_coverage", "EU: at, CH; europe: it")
    assert set_setting(store, "remote.region_coverage", coverage, "user").value == {
        "eu": ["at", "ch"], "europe": ["it"],
    }  # fmt: skip
    for wrong, message in (
        ({"mars": ["it"]}, "unknown region 'mars'"),
        ({"eu": ["xx"]}, "unknown country code"),
    ):
        with pytest.raises(SettingError, match=message):
            set_setting(store, "remote.region_coverage", wrong, "user")


@respx.mock
async def test_the_remote_call_carries_the_free_text_query_and_the_markets_own_words(ready):
    routes = mock_sources(respx.mock)
    await search_jobs(ready, SearchFilters(sources=["adzuna"], query="python"))
    remote = [c.request.url.params for c in routes["adzuna"].calls if "what_or" in c.request.url.params]
    assert [(p["what"], p["what_or"]) for p in remote] == [("python", "remoto remote telelavoro")]


@respx.mock
async def test_each_market_gets_one_remote_call_with_its_own_row(ready):
    routes = mock_sources(respx.mock)
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"], locations=["Milano"]))
    (remote,) = [
        call.request.url.params for call in routes["adzuna"].calls if "where" not in call.request.url.params
    ]
    assert (remote["what_or"], remote.get("what")) == ("remoto remote telelavoro", None)
    assert {r["scope"]: r["status"] for r in result["sources"]} == {"it": "fetched", "it:remote": "fetched"}
    _, groups = _plan(ready)
    (row,) = groups["it:remote"]
    assert (row["source"], row["status"], row["last_fetch"]["status"]) == ("adzuna", "active", "ok")
    assert groups["it"][0]["last_fetch"]["status"] == "ok"
    again = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    assert {r["scope"]: r["status"] for r in again["sources"]}["it:remote"] == "fetched"
    set_setting(ready, "remote", "onsite", "user")
    _, groups = _plan(ready)
    assert groups["it:remote"][0]["status"] == "remote market is off: set remote to anything but onsite"


@respx.mock
async def test_an_adzuna_remote_listing_with_no_region_is_included_with_no_flag(ready):
    routes = mock_sources(respx.mock)
    body = fixture("adzuna_it.json")
    remote = body["results"][0] | {
        "id": "901",
        "title": "Backend Engineer Remoto, full remote",
        "company": {"display_name": "RemoCo"},
        "description": "Posizione full remote per sviluppatori backend.",
    }
    routes["adzuna"].respond(json=body | {"results": [*body["results"], remote]})
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    job = _by_title(result)[("Backend Engineer Remoto, full remote", "RemoCo")]
    assert (job["flags"], job["remote"]) == ([ADZUNA_NOT_CHECKED], "remote")
    stored = ready.conn.execute(
        "SELECT hiring_region FROM jobs WHERE title = 'Backend Engineer Remoto, full remote'"
    )
    assert stored.fetchone()["hiring_region"] is None


@respx.mock
async def test_a_hybrid_option_in_a_remote_location_is_flagged_for_any_source(ready):
    routes = mock_sources(respx.mock)
    body = fixture("adzuna_it.json")
    hybrid = body["results"][0] | {
        "id": "902",
        "title": "Backend Engineer Flex, full remote",
        "company": {"display_name": "HybridCo"},
        "location": {"display_name": "Remote / Hybrid"},
        "description": "Posizione full remote per sviluppatori backend.",
    }
    routes["adzuna"].respond(json=body | {"results": [*body["results"], hybrid]})
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    assert (
        "remote, hybrid option"
        in _by_title(result)[("Backend Engineer Flex, full remote", "HybridCo")]["flags"]
    )


@respx.mock
async def test_a_cursor_with_a_superscript_digit_is_expired(ready):
    mock_sources(respx.mock)
    first = await search_jobs(ready, SearchFilters(limit=1))
    with pytest.raises(SettingError, match="run the search again"):
        await search_jobs(ready, SearchFilters(cursor=f"{first['next_cursor'].split(':')[0]}:\u00b2"))


@pytest.mark.parametrize(
    ("title", "company", "needs"),
    [
        ("Barista - Java Cafe", "Java Cafe", None),
        ("Receptionist - The Swift Group", "The Swift Group", None),
        ("Assistente di direzione - Phoenix Srl", "Phoenix Srl", None),
        ("Rust removal technician", "Acme", None),
        ("Node manager", "Acme", None),
        ("Commessa Flask Bar", "Acme", None),
        ("Senior Java Developer", "Acme", "needs Java, not on your resume"),
        ("Sviluppatore Python", "Acme", "needs Python, not on your resume"),
        ("Backend (Go)", "Acme", "needs Go, not on your resume"),
        ("Senior Java Platform Engineer", "Acme", "needs Java, not on your resume"),
        ("Developer - Java Cafe", "Java Cafe", None),
        ("Golang Developer", "Go", "needs Go, not on your resume"),
        ("Senior Java Developer", "R", "needs Java, not on your resume"),
        ("Java Engineer", "Acme", "needs Java, not on your resume"),
        ("Python Engineer", "Acme", "needs Python, not on your resume"),
        ("Java Dev", "Acme", "needs Java, not on your resume"),
        ("Senior Java Developers", "Acme", "needs Java, not on your resume"),
        ("Sviluppatori Java", "Acme", "needs Java, not on your resume"),
        ("Sviluppatrice Python", "Acme", "needs Python, not on your resume"),
        ("Programmatori Java", "Acme", "needs Java, not on your resume"),
        ("Back-end Golang", "Acme", "needs Go, not on your resume"),
        ("Frontend Java", "Acme", "needs Java, not on your resume"),
        ("Full-Stack Java", "Acme", "needs Java, not on your resume"),
        ("Fullstack Java", "Acme", "needs Java, not on your resume"),
    ],
)
def test_a_stack_word_in_a_title_is_a_requirement_only_for_it_roles(title, company, needs):
    families = all_families(load_packs(["it"]))
    judge = _judge(SearchFilters(), families=families, skills={"cobol"})
    job = {"title": title, "company": company, "description": ""}
    reason = judge._stack(job | {"extraction": extract(job)}, [])
    assert (reason.render() if reason else None) == needs


def test_a_non_tech_title_listing_python_is_never_set_aside_for_stack():
    families = all_families(load_packs(["it"]))
    judge = _judge(SearchFilters(), families=families, skills={"cobol"})
    job = {"title": "Marketing Analyst", "company": "Acme", "description": "Requirements: Python, SQL"}
    assert judge._stack(job | {"extraction": extract(job)}, []) is None


def test_a_bare_developer_title_is_not_an_other_family_for_a_marketing_search():
    families = all_families(load_packs(["it"]))
    filters = SearchFilters(role_families=["marketing"])
    judge = _judge(filters, families=families)
    flags: list[Message] = []
    assert judge._family({"title": "Real estate developer"}, flags) is None
    assert [f.render() for f in flags] == ["role family unclear"]


@pytest.mark.parametrize(
    ("locations", "shown", "where"),
    [
        (["Milano"], 4, ["Milano"]),
        (["Milano, Italia"], 4, ["Milano"]),
        (["Milano (MI)"], 4, ["Milano"]),
        (["Milan", "ITALIA"], 5, [None]),
        (["Italia", "Milano"], 5, [None]),
        (["Lombardy"], 4, ["Lombardia"]),
        (["Milano", "Roma"], 5, ["Milano", "Roma"]),
        (["Torino/Milano"], 4, ["Torino", "Milano"]),
        (["Venice, CA"], 0, ["Venice, CA"]),
        (["Milano", " "], 4, ["Milano"]),
        ([" "], 5, [None]),
    ],
)
@respx.mock
async def test_location_resolves_like_the_markets(ready, locations, shown, where):
    routes = mock_sources(respx.mock)
    set_setting(ready, "sources.disabled", ["adzuna:it:remote"], "user")
    result = await search_jobs(ready, SearchFilters(sources=["adzuna"], locations=locations))
    assert len(result["jobs"]) == shown
    assert [call.request.url.params.get("where") for call in routes["adzuna"].calls] == where


@respx.mock
async def test_listings_that_differ_only_by_gender_forms_are_one_job(ready):
    routes = mock_sources(respx.mock)
    posting = fixture("lever_prima.json")[0]  # type: ignore[index]
    routes["lever_prima_eu"].respond(
        json=[
            posting | {"id": "a", "text": "Sviluppatore/a backend"},
            posting | {"id": "b", "text": "Sviluppatore backend (m/f)"},
        ]
    )
    with ready.conn:
        set_notice(ready.conn, "jobs.merged_titles", 3)
    result = await search_jobs(ready, SearchFilters(sources=["lever"]))
    rows = ready.conn.execute(
        "SELECT dedupe_key, count(*) FROM jobs JOIN job_sources ON job_id = jobs.id GROUP BY jobs.id"
    ).fetchall()
    assert [tuple(row) for row in rows] == [("prima assicurazioni|sviluppatore backend|milano", 2)]
    assert result["notices"] == [
        "3 duplicate jobs merged: job titles now match without gender forms (/a, (m/f))"
    ]
