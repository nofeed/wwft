"""Workable widget API: one company's public career board per call; it answers 429 after fast bursts."""

from datetime import date, timedelta

from wwft.packs import Company
from wwft.sources import (
    Job,
    NormaliseContext,
    RawJob,
    SearchQuery,
    SourceError,
    SourceInfo,
    html_to_text,
)
from wwft.sources.ats import BoardAdapter

API = "https://apply.workable.com/api/v1/widget/accounts"


def listing_ids(jobs: list[RawJob]) -> list[str]:
    """One job open in several places is listed once per place under one shortcode: the id adds the
    place, then state and country, then the position, until it is unique."""
    ids: list[str] = []
    for position, raw in enumerate(jobs):
        place = [raw["shortcode"], raw.get("city")]
        wider = [*place, raw.get("state"), raw.get("country")]
        names = (":".join(str(part) for part in parts if part) for parts in (place, wider))
        ids.append(next((name for name in names if name not in ids), f"{raw['shortcode']}#{position}"))
    return ids


class Workable(BoardAdapter):
    info = SourceInfo(
        id="workable",
        name="Workable career pages",
        homepage="https://www.workable.com",
        terms_url="https://www.workable.com/terms/",
        legality="public_feed",
        legal_basis=(
            "Workable's public jobs widget feed, the one its customers embed on their own career pages. "
            "One call per company per fetch, read only, backing off when it answers 429."
        ),
        attribution="Link every listing to the company's own Workable posting.",
        # The feed answers 429 after about 30 fast calls.
        rate_limit_per_minute=20,
        ats="workable",
        feed_interval=timedelta(hours=6),
    )
    employer_key = "account_name"

    async def _board(self, company: Company) -> list[RawJob]:
        body = await self.fetch_json(f"{API}/{company.slug}", {"details": "true"})
        if body is None:
            raise SourceError(f"no Workable board named {company.slug!r}")
        ids = listing_ids(body["jobs"])
        return [
            raw | {"account_name": body["name"], "listing_id": i}
            for raw, i in zip(body["jobs"], ids, strict=True)
        ]

    async def search(self, query: SearchQuery) -> list[RawJob]:
        return await self._board(self.board(query.company))

    async def get(self, source_id: str, ctx: NormaliseContext) -> RawJob | None:
        board = await self._board(self.board(ctx.company))
        return next((raw for raw in board if raw["listing_id"] == source_id), None)

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        places = (raw.get("locations") or [{}])[0]
        published = raw.get("published_on") or raw.get("created_at")
        return Job(
            source=self.info.id,
            source_id=raw["listing_id"],
            url=raw["url"],
            title=raw["title"].strip(),
            company=self.employer_hint(raw, ctx),
            location=", ".join(part for part in (raw.get("city"), raw.get("country")) if part) or None,
            country=places.get("countryCode"),
            remote="remote" if raw.get("telecommuting") else "unknown",
            employment_type=raw.get("employment_type") or None,
            posted_at=date.fromisoformat(published[:10]) if published else None,
            raw=raw,
            description=html_to_text(raw.get("description") or ""),
        )
