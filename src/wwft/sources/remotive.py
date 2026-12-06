"""Remotive remote jobs: a feed fetched at most four times a day and searched from the local cache."""

from datetime import datetime, timedelta
from typing import Any

from wwft.sources import JobListing, SearchQuery, SourceAdapter, html_to_text

API = "https://remotive.com/api/remote-jobs"


class Remotive(SourceAdapter):
    name = "remotive"
    display_name = "Remotive"
    terms_url = "https://github.com/remotive-io/remote-jobs-api"
    legal_basis = (
        "Remotive's public API is offered so developers can share its jobs further, at most four calls a "
        "day. Every listing names Remotive and links back to its Remotive page; nothing is republished."
    )
    remote = True
    feed_interval = timedelta(hours=6)

    async def search(self, query: SearchQuery) -> list[JobListing]:
        response = await self.client.get(API)
        response.raise_for_status()
        return [self._listing(item) for item in response.json()["jobs"]]

    def _listing(self, item: dict[str, Any]) -> JobListing:
        return JobListing(
            source=self.name,
            source_id=str(item["id"]),
            url=item["url"],
            title=item["title"],
            company=(item.get("company_name") or "").strip() or None,
            remote="remote",
            hiring_region=(item.get("candidate_required_location") or "").strip() or None,
            employment_type=item.get("job_type") or None,
            posted_at=datetime.fromisoformat(item["publication_date"]).date(),
            raw=item,
            description=html_to_text(item.get("description") or ""),
        )
