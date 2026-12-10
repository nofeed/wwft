from dataclasses import replace
from datetime import timedelta

import httpx
import pytest
from support.fake_source import FAKE_INFO, BrokenSource, FakeSource, register_sources

import wwft
import wwft.sources as sources
from wwft.sources import (
    Country,
    Installed,
    NormaliseContext,
    SearchQuery,
    SourceError,
    discover_sources,
    stated_region,
    work_mode_note,
)
from wwft.sources.conformance import ConformanceError, check_adapter, metadata_problems


def test_built_in_adapters_are_registered():
    assert set(discover_sources()) == {"adzuna", "arbeitnow", "greenhouse", "lever", "remotive", "workable"}


def test_built_ins_know_their_origin_and_version():
    found = discover_sources()["adzuna"]
    assert (found.origin, found.version) == ("built-in", wwft.__version__)


def test_discovers_registered_adapters(monkeypatch):
    register_sources(monkeypatch, ("fake", "support.fake_source:FakeSource"))
    assert discover_sources() == {"fake": Installed(FakeSource, "third-party", "unknown")}


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        ([("fake", "support.fake_source:not_an_adapter")], "not a SourceAdapter"),
        ([("other", "support.fake_source:FakeSource")], "loads adapter named 'fake'"),
        ([("fake", "support.fake_source:FakeSource")] * 2, "two adapters"),
    ],
)
def test_bad_registrations(monkeypatch, entries, message):
    register_sources(monkeypatch, *entries)
    with pytest.raises(SourceError, match=message):
        discover_sources()


async def test_a_conforming_adapter_passes():
    async with httpx.AsyncClient() as client:
        results = await check_adapter(FakeSource({}, client), SearchQuery(query="backend"))
    assert [job.source for job in results] == ["fake", "fake"]


async def test_a_broken_adapter_lists_every_problem():
    async with httpx.AsyncClient() as client:
        with pytest.raises(ConformanceError) as info:
            await check_adapter(BrokenSource({}, client), SearchQuery())
    assert set(info.value.problems) == {
        "legal_basis must be a non-empty string",
        "id must be lowercase letters, digits and underscores",
        "terms_url must be an https URL",
        "legality must be one of official_api, public_feed, permitted_by_terms",
        "listing 1 has source 'fake'",
        "listing 1 url is not https",
        "source_id values must be unique within one search",
    }


async def test_search_must_return_raw_records_and_normalise_jobs():
    class WrongSearch(FakeSource):
        async def search(self, query):
            return ["x"]

    class WrongNormalise(FakeSource):
        def normalise(self, raw, query):
            return raw

    async with httpx.AsyncClient() as client:
        with pytest.raises(ConformanceError, match="list of raw records"):
            await check_adapter(WrongSearch({}, client), SearchQuery())
        with pytest.raises(ConformanceError, match="normalise must return a Job"):
            await check_adapter(WrongNormalise({}, client), SearchQuery())


def test_info_must_be_declared_and_filters_known():
    class NoInfo(FakeSource):
        info = None

    class OddFilters(FakeSource):
        info = replace(
            FAKE_INFO, rate_limit_per_minute=0, countries={"it": Country("EUR", frozenset({"colour"}))}
        )

    assert metadata_problems(NoInfo) == ["info must be a SourceInfo"]
    assert metadata_problems(OddFilters) == [
        "rate_limit_per_minute must be positive",
        "unknown supported filters ['colour']",
    ]


def test_a_country_can_override_the_supported_filters():
    info = replace(
        FAKE_INFO,
        supported_filters=frozenset({"query"}),
        countries={"it": Country("EUR", frozenset({"query", "locations"})), "de": Country("EUR")},
    )
    assert info.filters_for("it") == {"query", "locations"}
    assert info.filters_for("de") == info.filters_for("remote") == {"query"}


def test_contrib_adapters_know_their_origin():
    contrib = type("ContribSource", (FakeSource,), {"__module__": "wwft.contrib.example"})
    assert (sources.origin(contrib), sources.origin(FakeSource)) == ("contrib", "third-party")


def test_scopes_are_the_countries_plus_remote():
    info = replace(FAKE_INFO, countries={"it": Country("EUR")}, remote=True)
    assert (info.scopes, FAKE_INFO.scopes, FAKE_INFO.hiring_regions) == (["it", "remote"], [], ())


@pytest.mark.parametrize(
    ("location", "region"),
    [
        ("Remote - UK", "Remote - UK"),
        ("UK only", "UK only"),
        ("Fully Remote - UK only", "Fully Remote - UK only"),
        ("Remote", None),
        ("Remote only", None),
        ("Full remote", None),
        ("Remote job", None),
        ("Remote-first", None),
        ("Fully Remote", None),
        ("100% Remote", None),
        ("Remote / Hybrid", None),
        ("Remote or London, United Kingdom", None),  # an office option, not a hiring region
        ("London, United Kingdom", None),
        (None, None),
    ],
)
def test_only_a_location_naming_where_a_remote_hire_may_be_is_a_region(location, region):
    assert stated_region(location) == region


@pytest.mark.parametrize(
    ("location", "note"),
    [
        ("Remote / Hybrid", "hybrid"),
        ("Remote or Hybrid", "hybrid"),
        ("Remote or Onsite", None),
        ("Remote or Worldwide", None),
        ("Remote or London, United Kingdom", "office:London, United Kingdom"),
        ("London or Remote", "office:London"),
        ("Remote - UK", None),
        ("Hybrid", None),  # no remote option to note
        (None, None),
    ],
)
def test_a_remote_location_can_add_a_work_mode_note(location, note):
    assert work_mode_note(location) == note


async def test_a_description_must_be_plain_text_without_structured_fields():
    class Marked(FakeSource):
        def normalise(self, raw, ctx):
            job = super().normalise(raw, ctx)
            text = "<p>Build APIs</p>" if raw["id"] == 1 else "Build APIs\nSalary: 50k"
            return job.model_copy(update={"description": text})

    async with httpx.AsyncClient() as client:
        with pytest.raises(ConformanceError) as info:
            await check_adapter(Marked({}, client), SearchQuery())
    assert set(info.value.problems) == {
        "listing 1 description is not plain text",
        "listing 2 description repeats a structured field",
    }


def test_a_feed_interval_and_a_source_side_query_exclude_each_other():
    with pytest.raises(SourceError, match="feed interval"):
        replace(FAKE_INFO, supported_filters=frozenset({"query"}), feed_interval=timedelta(hours=6))
    with pytest.raises(SourceError, match="feed interval"):
        replace(
            FAKE_INFO,
            countries={"it": Country("EUR", frozenset({"query"}))},
            feed_interval=timedelta(hours=6),
        )
    assert replace(FAKE_INFO, feed_interval=timedelta(hours=6)).feed_interval


async def test_the_optional_members_default_to_no_answer():
    async with httpx.AsyncClient() as client:
        adapter = FakeSource({}, client)
    ctx = NormaliseContext(SearchQuery())
    job = adapter.normalise({"id": 1, "title": "x"}, ctx)
    assert await adapter.get("1", ctx) is None
    assert await adapter.is_live(job, ctx) is None
    assert adapter.employer_hint({}, ctx) is None
