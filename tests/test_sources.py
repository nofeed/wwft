import time
from dataclasses import replace
from datetime import datetime, timedelta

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
    assert set(discover_sources()) == {
        "adzuna", "arbeitnow", "greenhouse", "jooble", "lever", "remotive", "workable",
    }  # fmt: skip


def test_built_ins_know_their_origin_and_version():
    found = discover_sources()["adzuna"]
    assert (found.origin, found.version) == ("built-in", wwft.__version__)


def test_discovers_registered_adapters(monkeypatch):
    register_sources(monkeypatch, ("fake", "support.fake_source:FakeSource"))
    assert discover_sources() == {"fake": Installed(FakeSource, "third-party", "unknown")}


@pytest.mark.parametrize(
    ("entries", "message", "kept"),
    [
        ([("fake", "support.fake_source:not_an_adapter")], "not a SourceAdapter", []),
        ([("other", "support.fake_source:FakeSource")], "loads adapter named 'fake'", []),
        ([("fake", "support.fake_source:FakeSource")] * 2, "two adapters", ["fake"]),
        ([("bad", "support.bad_plugin:Bad")], "feed interval", []),
        ([("gone", "support.no_such_module:Gone")], "No module named", []),
        ([("gone", "support.fake_source:missing")], "missing", []),
        ([("noinfo", "support.fake_source:NoInfo")], "info", []),
    ],
)
def test_a_bad_registration_is_skipped_with_its_reason(monkeypatch, entries, message, kept):
    register_sources(monkeypatch, *entries)
    found, rejected = sources.load_sources()
    assert list(found) == kept
    assert len(rejected) == 1 and message in next(iter(rejected.values()))
    assert list(discover_sources()) == kept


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
        "date_kind must be one of posted, created, listed",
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

    class Credited(FakeSource):
        info = replace(FAKE_INFO, credit="Fonte: Fake")

    assert metadata_problems(NoInfo) == ["info must be a SourceInfo"]
    assert metadata_problems(OddFilters) == [
        "rate_limit_per_minute must be positive",
        "unknown supported filters ['colour']",
    ]
    assert metadata_problems(Credited) == []
    for credit in ("", "  ", "Fonte: Fake\n", "Fonte:\nFake"):
        Credited.info = replace(FAKE_INFO, credit=credit)
        assert metadata_problems(Credited) == ["credit, when set, must be one non-empty line"]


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


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("<p>Build APIs</p>", "is not plain text"),
        ("Fish &amp; chips", "is not plain text"),
        ("Build APIs\nSalary: 50k", "repeats a structured field"),
        ("Build APIs\nCompany: Acme", "repeats a structured field"),
        ("Build APIs\nLocation: Milano", "repeats a structured field"),
        ("Build APIs\nContract: permanent", "repeats a structured field"),
    ],
)
async def test_a_description_must_be_plain_text_without_structured_fields(text, problem):
    class Marked(FakeSource):
        def normalise(self, raw, ctx):
            return super().normalise(raw, ctx).model_copy(update={"description": text})

    async with httpx.AsyncClient() as client:
        with pytest.raises(ConformanceError) as info:
            await check_adapter(Marked({}, client), SearchQuery())
    assert set(info.value.problems) == {f"listing {n} description {problem}" for n in (1, 2)}


def test_a_plain_description_with_an_ampersand_conforms():
    assert sources.html_to_text("<p>Fish &amp; chips</p>") == "Fish & chips"


@pytest.mark.parametrize(
    ("markup", "text"),
    [
        ("<ul><li>A</li><li>B <b>bold</b></li></ul>", "- A\n- B bold"),
        ("<p>One</p><p>Two<br>three<br/>four</p>", "One\nTwo\nthree\nfour"),
        ("<h3>Head</h3>Body &amp; more", "Head\nBody & more"),
        ("5 < 6 and 7 > 6", "5 < 6 and 7 > 6"),
        ("A<script>var x = '<p>';</script>B<style>p {}</style>C", "ABC"),
        ("<div>  spaced \n  out  </div>", "spaced out"),
        ("", ""),
    ],
)
def test_html_to_text_reads_a_page(markup, text):
    assert sources.html_to_text(markup) == text


@pytest.mark.parametrize(
    "hostile",
    [
        "<a " * 70000,
        "<" * 200000,
        "<li>" * 50000,
        "&" * 200000,
        "<!--" * 50000,
        "<script>" * 50000,
        "<p>" * 90000 + ">",
        "<" * 800000 + ">",  # the old per-"<" search for ">" took 8 s here
        "5 < 6 " * 400000 + ">",
    ],
)
def test_html_to_text_is_linear_on_hostile_input(hostile):
    started = time.process_time()  # CPU time: a loaded machine does not fail it
    sources.html_to_text(hostile)
    assert time.process_time() - started < 2


class _Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 10, 12, 0, 0, tzinfo=tz)


@pytest.mark.parametrize(
    ("header", "until"),
    [
        ("90", "2026-12-10T12:01:30+00:00"),
        ("0", "2026-12-10T12:00:01+00:00"),
        ("999999", "2026-12-10T13:00:00+00:00"),
        ("-5", "2026-12-10T12:01:00+00:00"),
        ("٣", "2026-12-10T12:01:00+00:00"),
        ("1_0", "2026-12-10T12:01:00+00:00"),
        ("9" * 5000, "2026-12-10T12:01:00+00:00"),
        ("Wed, 21 Oct 2026 07:28:00 GMT", "2026-12-10T12:01:00+00:00"),
        (None, "2026-12-10T12:01:00+00:00"),
    ],
)
def test_a_429_waits_the_bounded_retry_after(monkeypatch, header, until):
    monkeypatch.setattr(sources, "datetime", _Frozen)
    headers = [(b"Retry-After", header.encode())] if header is not None else []
    with pytest.raises(sources.RateLimited) as info:
        sources.checked(httpx.Response(429, headers=headers))
    assert info.value.until == until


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


def test_two_failures_with_one_name_are_both_listed(monkeypatch):
    register_sources(
        monkeypatch, ("x", "support.fake_source:missing"), ("x", "support.fake_source:not_an_adapter")
    )
    found, rejected = sources.load_sources()
    assert found == {} and set(rejected) == {
        "support.fake_source:missing",
        "support.fake_source:not_an_adapter",
    }


def test_a_built_in_keeps_its_id_against_a_third_party_registration(monkeypatch):
    register_sources(
        monkeypatch,
        ("lever", "support.fake_source:FakeLever"),
        ("lever", "wwft.sources.lever:Lever"),
    )
    found, rejected = sources.load_sources()
    assert found["lever"].origin == "built-in" and list(rejected) == ["support.fake_source:FakeLever"]


@pytest.mark.parametrize(
    ("markup", "text"),
    [
        ("<table><tr><td>A</td><td>B</td></tr><tr><th>C</th><td>D</td></tr></table>", "A B\nC D"),
        ("<dl><dt>Term</dt><dd>Meaning</dd></dl>x<hr>y<img src=a>z", "Term\nMeaning\nx\ny z"),
        ("<section>One</section><article>Two</article><blockquote>Three</blockquote>", "One\nTwo\nThree"),
        ("<!-- a > b -->x", "x"),
        ("<!DOCTYPE html>x", "x"),
        ("A<script src=x />B<style/>C", "ABC"),
        ("<!-- never closed", ""),
    ],
)
def test_html_to_text_separates_blocks_cells_and_skips_comments(markup, text):
    assert sources.html_to_text(markup) == text
