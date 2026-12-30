"""Arbeitnow job board API: a feed of mostly German jobs, used here for its remote listings."""

import re
from datetime import UTC, datetime, timedelta

from wwft.eligibility import country_named
from wwft.sources import (
    REMOTE_SCOPE,
    Country,
    Job,
    NormaliseContext,
    RawJob,
    SearchQuery,
    SourceAdapter,
    SourceInfo,
    checked,
    html_to_text,
    stated_region,
)

API = "https://www.arbeitnow.com/api/job-board-api"
MAX_PAGES = 3
# The feed has no country field; each ad's closing link names it: "Find Jobs in France on Arbeitnow".
_COUNTRY = re.compile(r"\bJobs in (?:the )?([^\n]{2,40}) on Arbeitnow\s*$")


def country_of(description: str) -> str | None:
    closing = _COUNTRY.search(description)
    return country_named(closing[1]) if closing else None


class Arbeitnow(SourceAdapter):
    info = SourceInfo(
        id="arbeitnow",
        name="Arbeitnow",
        homepage="https://www.arbeitnow.com",
        terms_url="https://www.arbeitnow.com/terms",
        legality="official_api",
        legal_basis=(
            "Arbeitnow's free public API allows personal, non-commercial use. Listings are cached locally "
            "for one person."
        ),
        attribution="Personal, non-commercial use; link back to the Arbeitnow listing.",
        rate_limit_per_minute=50,
        countries={"de": Country("EUR")},
        remote=True,
        feed_interval=timedelta(hours=6),
    )

    async def search(self, query: SearchQuery) -> list[RawJob]:
        items: list[RawJob] = []
        for page in range(1, MAX_PAGES + 1):
            if page > 1 and not self.client.budget_left():
                break
            response = await self.client.get(API, params={"page": page})
            body = checked(response).json()
            items.extend(body["data"])
            if not (body.get("links") or {}).get("next"):
                break
        if query.country == REMOTE_SCOPE:
            return [item for item in items if item.get("remote") is True]
        return items

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        location = (raw.get("location") or "").strip() or None
        is_remote = raw.get("remote") is True
        description = html_to_text(raw.get("description") or "")
        return Job(
            source=self.info.id,
            source_id=raw["slug"],
            url=raw["url"],
            title=raw["title"],
            company=raw.get("company_name") or None,
            location=location,
            country=country_of(description),
            remote="remote" if is_remote else "unknown",
            hiring_region=stated_region(location) if is_remote else None,
            employment_type=", ".join(raw.get("job_types") or []) or None,
            posted_at=datetime.fromtimestamp(int(raw["created_at"]), UTC).date(),
            raw=raw,
            description=description,
        )
