"""Remotive remote jobs: a feed fetched at most four times a day and searched from the local cache."""

from datetime import timedelta

from wwft.sources import (
    Job,
    NormaliseContext,
    RawJob,
    SearchQuery,
    SourceAdapter,
    SourceInfo,
    day_of,
    html_to_text,
)

API = "https://remotive.com/api/remote-jobs"


class Remotive(SourceAdapter):
    info = SourceInfo(
        id="remotive",
        name="Remotive",
        homepage="https://remotive.com",
        terms_url="https://github.com/remotive-io/remote-jobs-api",
        legality="official_api",
        legal_basis=(
            "Remotive's public API is offered so developers can share its jobs further, at most four calls "
            "a day; nothing is republished."
        ),
        attribution="Name Remotive as the source and link back to its Remotive page.",
        rate_limit_per_minute=4 / (24 * 60),
        remote=True,
        feed_interval=timedelta(hours=6),
    )

    async def search(self, query: SearchQuery) -> list[RawJob]:
        response = await self.client.get(API)
        response.raise_for_status()
        jobs: list[RawJob] = response.json()["jobs"]
        return jobs

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        return Job(
            source=self.info.id,
            source_id=str(raw["id"]),
            url=raw["url"],
            title=raw["title"],
            company=(raw.get("company_name") or "").strip() or None,
            remote="remote",
            hiring_region=(raw.get("candidate_required_location") or "").strip() or None,
            employment_type=raw.get("job_type") or None,
            posted_at=day_of(raw["publication_date"]),
            raw=raw,
            description=html_to_text(raw.get("description") or ""),
        )
