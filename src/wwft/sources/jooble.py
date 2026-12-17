"""Jooble REST API: one live query per search, one key per country domain."""

from wwft.sources import (
    Country,
    Job,
    NormaliseContext,
    RawJob,
    SearchQuery,
    SourceAdapter,
    SourceError,
    SourceInfo,
    checked,
    day_of,
)

# A country key answers only on its own domain (it.jooble.org for Italy).
API = "https://{country}.jooble.org/api/{key}"


class Jooble(SourceAdapter):
    info = SourceInfo(
        id="jooble",
        name="Jooble",
        homepage="https://jooble.org",
        terms_url="https://jooble.org/info/terms",
        legality="permitted_by_terms",
        legal_basis=(
            "No API terms found that cover personal use. Each user brings their own key and answers for "
            "their own use; wwft keeps Jooble data on the user's machine and never publishes it."
        ),
        attribution=(
            'Label every listing "Jooble", linked to the local Jooble domain. '
            "Listings are pointers: the user opens the ad to check the details."
        ),
        # 100 requests a day per key: at most one every 30 minutes (48 a day) leaves room for manual use.
        rate_limit_per_minute=48 / (24 * 60),
        key_fields=("key",),
        countries={"it": Country("EUR")},
        supported_filters=frozenset({"query"}),
    )

    async def search(self, query: SearchQuery) -> list[RawJob]:
        if query.country not in self.info.countries:
            raise SourceError(f"Jooble does not cover {query.country!r}")
        # One request, no paging: with several places, the whole country; the core filters by place.
        body = {
            "keywords": query.query or ", ".join(query.keywords),
            "location": query.locations[0] if len(query.locations) == 1 else "",
            "ResultOnPage": query.limit,
        }
        response = await self.client.post(API.format(country=query.country, key=self.keys["key"]), body)
        found: dict[str, RawJob] = {}
        for raw in checked(response).json()["jobs"]:
            # A record without an id still reaches normalise, which skips it.
            found.setdefault(str(raw.get("id") or f"no id {len(found)}"), raw)
        return list(found.values())

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        # A pointer: the API snippet is a summary, so no ad text is kept (details come from an ATS copy).
        # Pay is a string with no unit ("30.000 € - 40.000 €"): left in raw, not read as yearly pay.
        return Job(
            source=self.info.id,
            source_id=str(raw["id"]),
            url=raw["link"],
            title=raw["title"],
            company=raw.get("company") or None,
            location=raw.get("location") or None,
            country=(ctx.country or "").upper() or None,
            employment_type=raw.get("type") or None,
            posted_at=day_of(raw.get("updated")),
            raw=raw,
        )
