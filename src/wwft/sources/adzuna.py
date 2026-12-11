"""Adzuna job search API: live queries per country, one per location (capped per search)."""

from datetime import datetime
from typing import Any

from wwft.sources import (
    Country,
    Job,
    NormaliseContext,
    RawJob,
    SearchQuery,
    SourceAdapter,
    SourceError,
    SourceInfo,
)

API = "https://api.adzuna.com/v1/api/jobs/{country}/search/1"


class Adzuna(SourceAdapter):
    info = SourceInfo(
        id="adzuna",
        name="Adzuna",
        homepage="https://www.adzuna.com",
        terms_url="https://developer.adzuna.com/docs/terms_of_service",
        legality="permitted_by_terms",
        legal_basis=(
            "Adzuna's API terms list personal job search as a permitted use. Each user brings their own "
            "key; one account per person."
        ),
        attribution=(
            'Label every listing "Adzuna", linked to the local Adzuna domain. '
            "Listings are pointers: the user opens the ad to check the details."
        ),
        # The terms state no number ("the limits are shown in your account"): a conservative default.
        rate_limit_per_minute=60,
        key_fields=("app_id", "app_key"),
        countries={
            "it": Country("EUR"),
            "de": Country("EUR"),
            "fr": Country("EUR"),
            "es": Country("EUR"),
            "nl": Country("EUR"),
            "at": Country("EUR"),
            "be": Country("EUR"),
            "gb": Country("GBP"),
            "ch": Country("CHF"),
            "pl": Country("PLN"),
        },
        supported_filters=frozenset({"query", "locations", "posted_within_days"}),
        remote_per_country=True,
    )

    async def search(self, query: SearchQuery) -> list[RawJob]:
        if query.country not in self.info.countries:
            raise SourceError(f"Adzuna does not cover {query.country!r}")
        params: dict[str, Any] = {
            "app_id": self.keys["app_id"],
            "app_key": self.keys["app_key"],
            "results_per_page": min(query.limit, 50),
            "sort_by": "date",
        }
        if query.query:
            params["what"] = query.query
        # One country's remote jobs: the remote words instead of role keywords (one what_or), no place.
        # what_or matches single words: a phrase would match on each of its words, so phrases stay out.
        words = [word for word in query.remote_words or query.keywords if " " not in word]
        if words and (query.remote_words or not query.query):
            params["what_or"] = " ".join(words)
        if query.posted_within_days:
            params["max_days_old"] = query.posted_within_days
        places = query.locations[: query.max_locations]
        # Past the cap, one call without a place; the core filters those by location itself.
        wheres: list[str | None] = [*places] + ([None] if len(places) < len(query.locations) else [])
        found: dict[str, RawJob] = {}
        for call, where in enumerate(wheres or [None]):
            if call and not self.client.budget_left():
                break
            response = await self.client.get(
                API.format(country=query.country), params=params | ({"where": where} if where else {})
            )
            response.raise_for_status()
            for raw in response.json()["results"]:
                # A record without an id still reaches normalise, which skips it.
                found.setdefault(str(raw.get("id") or f"no id {len(found)}"), raw)
        return list(found.values())

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        # A pointer: the API snippet is a summary, so no ad text is kept (details come from an ATS copy).
        # Adzuna fills in its own salary estimate when the ad states none; that is not stated pay.
        stated = str(raw.get("salary_is_predicted")) != "1"
        salary_min = raw.get("salary_min") if stated else None
        salary_max = raw.get("salary_max") if stated else None
        created = raw.get("created")
        return Job(
            source=self.info.id,
            source_id=str(raw["id"]),
            url=raw["redirect_url"],
            title=raw["title"],
            company=(raw.get("company") or {}).get("display_name"),
            location=(raw.get("location") or {}).get("display_name"),
            country=(ctx.country or "").upper() or None,
            salary_min=salary_min,
            salary_max=salary_max,
            currency=ctx.currency if salary_min or salary_max else None,
            employment_type=raw.get("contract_time"),
            posted_at=datetime.fromisoformat(created.replace("Z", "+00:00")).date() if created else None,
            raw=raw,
        )
