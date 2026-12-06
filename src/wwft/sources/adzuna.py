"""Adzuna job search API: one live query per country."""

from datetime import datetime
from typing import Any

from wwft.sources import JobListing, SearchQuery, SourceAdapter, SourceError, work_mode

API = "https://api.adzuna.com/v1/api/jobs/{country}/search/1"


class Adzuna(SourceAdapter):
    name = "adzuna"
    display_name = "Adzuna"
    terms_url = "https://developer.adzuna.com/docs/terms_of_service"
    legal_basis = (
        "Adzuna's API terms list personal job search as a permitted use. Each user brings their own key; "
        "every listing is labelled Adzuna and links to the local Adzuna page."
    )
    key_fields = ("app_id", "app_key")
    countries = {
        "it": "EUR",
        "de": "EUR",
        "fr": "EUR",
        "es": "EUR",
        "nl": "EUR",
        "at": "EUR",
        "be": "EUR",
        "gb": "GBP",
        "ch": "CHF",
        "pl": "PLN",
    }

    async def search(self, query: SearchQuery) -> list[JobListing]:
        if query.country not in self.countries:
            raise SourceError(f"Adzuna does not cover {query.country!r}")
        params: dict[str, Any] = {
            "app_id": self.keys["app_id"],
            "app_key": self.keys["app_key"],
            "results_per_page": min(query.limit, 50),
            "sort_by": "date",
        }
        if query.query:
            params["what"] = query.query
        elif query.keywords:
            params["what_or"] = " ".join(query.keywords)
        if query.posted_within_days:
            params["max_days_old"] = query.posted_within_days
        response = await self.client.get(API.format(country=query.country), params=params)
        response.raise_for_status()
        currency = self.countries[query.country]
        return [self._listing(item, query.country, currency) for item in response.json()["results"]]

    def _listing(self, item: dict[str, Any], country: str, currency: str) -> JobListing:
        description = item.get("description") or ""
        return JobListing(
            source=self.name,
            source_id=str(item["id"]),
            url=item["redirect_url"],
            title=item["title"],
            company=(item.get("company") or {}).get("display_name"),
            location=(item.get("location") or {}).get("display_name"),
            country=country.upper(),
            remote=work_mode(item["title"], description),
            salary_min=item.get("salary_min"),
            salary_max=item.get("salary_max"),
            currency=currency if item.get("salary_min") or item.get("salary_max") else None,
            employment_type=item.get("contract_time"),
            posted_at=datetime.fromisoformat(item["created"].replace("Z", "+00:00")).date(),
            raw=item,
            description=description,
        )
