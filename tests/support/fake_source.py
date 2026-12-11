from dataclasses import replace
from importlib.metadata import EntryPoint

import pytest

import wwft.sources as sources
from wwft.sources import Job, NormaliseContext, RawJob, SearchQuery, SourceAdapter, SourceInfo

FAKE_INFO = SourceInfo(
    id="fake",
    name="Fake jobs",
    homepage="https://fake.example",
    terms_url="https://fake.example/terms",
    legality="official_api",
    legal_basis="Test double; no real source is contacted.",
    attribution="Name Fake jobs.",
    rate_limit_per_minute=60,
    countries={},
)


class FakeSource(SourceAdapter):
    info = FAKE_INFO

    async def search(self, query: SearchQuery) -> list[RawJob]:
        return [{"id": n, "title": query.query} for n in (1, 2)]

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        return Job(
            source=self.info.id,
            source_id=str(raw["id"]),
            url=f"https://fake.example/jobs/{raw['id']}",
            title=raw["title"],
        )


class BrokenSource(FakeSource):
    info = replace(
        FAKE_INFO,
        id="Broken-Source",
        terms_url="http://fake.example/terms",
        legal_basis="",
        legality="scraping",  # type: ignore[arg-type]
        date_kind="published",  # type: ignore[arg-type]
    )

    async def search(self, query: SearchQuery) -> list[RawJob]:
        return [{"id": 1}, {"id": 1}]

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        return Job(source="fake", source_id="1", url="http://fake.example/1", title="x")


class FakeLever(FakeSource):
    info = replace(FAKE_INFO, id="lever")


class NoInfo(SourceAdapter):
    async def search(self, query: SearchQuery) -> list[RawJob]:
        return []

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        raise NotImplementedError


not_an_adapter = object()


def register_sources(monkeypatch: pytest.MonkeyPatch, *entries: tuple[str, str]) -> None:
    """Make (name, "module:Class") pairs the only installed source adapters."""
    monkeypatch.setattr(sources, "entry_points", lambda group: [EntryPoint(n, v, group) for n, v in entries])
