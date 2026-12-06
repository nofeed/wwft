"""Lever postings API: one company's public career board per call, global or EU host."""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from wwft.sources import JobListing, SearchQuery, SourceAdapter, SourceError, WorkMode

HOSTS = ("https://api.lever.co", "https://api.eu.lever.co")
WORKPLACE: dict[str, WorkMode] = {
    "remote": "remote",
    "hybrid": "hybrid",
    "on-site": "onsite",
    "onsite": "onsite",
}


class Lever(SourceAdapter):
    name = "lever"
    display_name = "Lever career pages"
    terms_url = "https://github.com/lever/postings-api"
    legal_basis = (
        "Lever documents published postings as publicly viewable and readable by third parties. One call "
        "per company per fetch, read only, and every listing links to the company's own posting."
    )
    ats = "lever"
    feed_interval = timedelta(hours=6)

    async def search(self, query: SearchQuery) -> list[JobListing]:
        if query.company is None:
            raise SourceError("Lever needs a company board")
        for host in HOSTS:
            response = await self.client.get(
                f"{host}/v0/postings/{query.company.slug}", params={"mode": "json"}
            )
            if response.status_code != httpx.codes.NOT_FOUND:
                response.raise_for_status()
                return [self._listing(item, query.company.name) for item in response.json()]
        raise SourceError(f"no Lever board named {query.company.slug!r}")

    def _listing(self, item: dict[str, Any], company: str) -> JobListing:
        categories = item.get("categories") or {}
        salary = item.get("salaryRange") or {}
        workplace = WORKPLACE.get(item.get("workplaceType") or "", "unknown")
        return JobListing(
            source=self.name,
            source_id=item["id"],
            url=item["hostedUrl"],
            title=item["text"],
            company=company,
            location=categories.get("location"),
            country=item.get("country"),
            remote=workplace,
            hiring_region=categories.get("location") if workplace == "remote" else None,
            salary_min=salary.get("min"),
            salary_max=salary.get("max"),
            currency=salary.get("currency"),
            employment_type=categories.get("commitment"),
            posted_at=datetime.fromtimestamp(item["createdAt"] / 1000, UTC).date(),
            raw=item,
            description=item.get("descriptionPlain") or "",
        )
