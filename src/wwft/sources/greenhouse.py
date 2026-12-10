"""Greenhouse Job Board API: one company's public career board per call."""

import html
from datetime import date, timedelta
from http import HTTPStatus

from wwft.sources import (
    Job,
    NormaliseContext,
    RawJob,
    SearchQuery,
    SourceError,
    SourceInfo,
    checked,
    html_to_page_text,
)
from wwft.sources.ats import BoardAdapter

API = "https://boards-api.greenhouse.io/v1/boards"


class Greenhouse(BoardAdapter):
    info = SourceInfo(
        id="greenhouse",
        name="Greenhouse career pages",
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
    )
    employer_key = "company_name"

    async def search(self, query: SearchQuery) -> list[RawJob]:
        company = self.board(query.company)
        response = await self.client.get(f"{API}/{company.slug}/jobs", params={"content": "true"})
        if response.status_code == HTTPStatus.NOT_FOUND:
            raise SourceError(f"no Greenhouse board named {company.slug!r}")
        postings: list[RawJob] = checked(response).json()["jobs"]
        return postings

    async def get(self, source_id: str, ctx: NormaliseContext) -> RawJob | None:
        response = await self.client.get(f"{API}/{self.board(ctx.company).slug}/jobs/{source_id}")
        if response.status_code == HTTPStatus.NOT_FOUND:
            return None
        posting: RawJob = checked(response).json()
        return posting

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        published = raw.get("first_published") or raw.get("updated_at")
        return Job(
            source=self.info.id,
            source_id=str(raw["id"]),
            url=raw["absolute_url"],
            title=raw["title"].strip(),
            company=self.employer_hint(raw, ctx),
            location=(raw.get("location") or {}).get("name"),
            posted_at=date.fromisoformat(published[:10]) if published else None,
            raw=raw,
            description=html_to_page_text(html.unescape(raw.get("content") or "")),
        )
