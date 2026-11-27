"""Arbeitnow job board API: a feed of mostly German jobs, used here for its remote listings."""

from datetime import UTC, datetime, timedelta
from typing import Any

from wwft.sources import REMOTE_SCOPE, JobListing, SearchQuery, SourceAdapter, html_to_text, work_mode

API = "https://www.arbeitnow.com/api/job-board-api"
MAX_PAGES = 3
REGION_WORDS = ("remote", "homeoffice", "home office", "remote job")


class Arbeitnow(SourceAdapter):
    name = "arbeitnow"
    display_name = "Arbeitnow"
    terms_url = "https://www.arbeitnow.com/terms"
    legal_basis = (
        "Arbeitnow's free public API allows personal, non-commercial use and asks for a link back. "
        "Listings are cached locally for one person and every one links to its Arbeitnow page."
    )
    countries = {"de": "EUR"}
    remote = True
    feed_interval = timedelta(hours=6)

    async def search(self, query: SearchQuery) -> list[JobListing]:
        items: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            response = await self.client.get(API, params={"page": page})
            response.raise_for_status()
            body = response.json()
            items.extend(body["data"])
            if not (body.get("links") or {}).get("next"):
                break
        listings = [self._listing(item) for item in items]
        if query.country == REMOTE_SCOPE:
            return [job for job in listings if job.remote == "remote"]
        return listings

    def _listing(self, item: dict[str, Any]) -> JobListing:
        location = (item.get("location") or "").strip() or None
        is_remote = item.get("remote") is True
        stated_region = location if location and location.lower() not in REGION_WORDS else None
        return JobListing(
            source=self.name,
            source_id=item["slug"],
            url=item["url"],
            title=item["title"],
            company=item.get("company_name") or None,
            location=location,
            country="DE",
            remote="remote" if is_remote else work_mode(item["title"]),
            hiring_region=stated_region if is_remote else None,
            employment_type=", ".join(item.get("job_types") or []) or None,
            posted_at=datetime.fromtimestamp(int(item["created_at"]), UTC).date(),
            raw=item,
            description=html_to_text(item.get("description") or ""),
        )
