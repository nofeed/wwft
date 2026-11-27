from importlib.metadata import EntryPoint

import httpx
import pytest
from support.fake_source import BrokenSource, FakeSource

import wwft.sources as sources
from wwft.sources import SearchQuery, SourceError, discover_sources
from wwft.sources.conformance import ConformanceError, check_adapter


def _register(monkeypatch, *entries):
    monkeypatch.setattr(sources, "entry_points", lambda group: [EntryPoint(n, v, group) for n, v in entries])


def test_built_in_adapters_are_registered():
    assert set(discover_sources()) == {"adzuna", "arbeitnow", "lever", "remotive"}


def test_discovers_registered_adapters(monkeypatch):
    _register(monkeypatch, ("fake", "support.fake_source:FakeSource"))
    assert discover_sources() == {"fake": FakeSource}


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        ([("fake", "support.fake_source:not_an_adapter")], "not a SourceAdapter"),
        ([("other", "support.fake_source:FakeSource")], "loads adapter named 'fake'"),
        ([("fake", "support.fake_source:FakeSource")] * 2, "two adapters"),
    ],
)
def test_bad_registrations(monkeypatch, entries, message):
    _register(monkeypatch, *entries)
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
        "name must be lowercase letters, digits and underscores",
        "terms_url must be an https URL to the source's terms",
        "listing 1 has source 'fake'",
        "listing 1 url is not https",
        "source_id values must be unique within one search",
    }


async def test_search_must_return_job_listings():
    class Wrong(FakeSource):
        async def search(self, query):
            return [{"title": "x"}]

    async with httpx.AsyncClient() as client:
        with pytest.raises(ConformanceError, match="list of JobListing"):
            await check_adapter(Wrong({}, client), SearchQuery())
