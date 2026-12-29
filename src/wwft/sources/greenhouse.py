"""Greenhouse Job Board API: one company's public career board per call."""

import html
from datetime import timedelta

from wwft.sources import (
    Job,
    NormaliseContext,
    RawJob,
    SearchQuery,
    SourceError,
    SourceInfo,
    day_of,
    html_to_text,
    says_remote,
    stated_region,
)
from wwft.sources.ats import BoardAdapter

API = "https://boards-api.greenhouse.io/v1/boards"


class Greenhouse(BoardAdapter):
    info = SourceInfo(
        id="greenhouse",
        name="Greenhouse",
        homepage="https://www.greenhouse.com",
        terms_url="https://developers.greenhouse.io/job-board.html",
        legality="official_api",
        legal_basis=(
            "Greenhouse documents the Job Board API as public and unauthenticated for reading published "
            "jobs. One call per company per fetch, read only."
        ),
        attribution="Link every listing to the company's own Greenhouse posting.",
        rate_limit_per_minute=60,
        ats="greenhouse",
        feed_interval=timedelta(hours=6),
        date_kind="posted",
    )
    employer_key = "company_name"

    async def search(self, query: SearchQuery) -> list[RawJob]:
        company = self.board(query.company)
        body = await self.fetch_json(f"{API}/{company.slug}/jobs", {"content": "true"})
        if body is None:
            raise SourceError(f"no Greenhouse board named {company.slug!r}")
        postings: list[RawJob] = body["jobs"]
        return postings

    async def get(self, source_id: str, ctx: NormaliseContext) -> RawJob | None:
        posting: RawJob | None = await self.fetch_json(
            f"{API}/{self.board(ctx.query.company).slug}/jobs/{source_id}"
        )
        return posting

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        location = (raw.get("location") or {}).get("name")
        return Job(
            source=self.info.id,
            source_id=str(raw["id"]),
            url=raw["absolute_url"],
            title=raw["title"].strip(),
            company=self.employer_hint(raw, ctx),
            location=location,
            remote="remote" if says_remote(location) else "unknown",
            hiring_region=stated_region(location) if says_remote(location) else None,
            posted_at=day_of(raw.get("first_published")),
            updated_at=day_of(raw.get("updated_at")),
            raw=raw,
            description=html_to_text(html.unescape(raw.get("content") or "")),
        )
