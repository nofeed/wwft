"""Lever postings API: one company's public career board per call, global or EU host."""

from datetime import UTC, datetime, timedelta

from wwft.packs import Company
from wwft.sources import (
    Job,
    NormaliseContext,
    PayPeriod,
    RateLimited,
    RawJob,
    SearchQuery,
    SourceError,
    SourceInfo,
    WorkMode,
    html_to_text,
    stated_region,
)
from wwft.sources.ats import BoardAdapter

HOSTS = {"global": "https://api.lever.co", "eu": "https://api.eu.lever.co"}
PAGE_SIZE = 100
WORKPLACE: dict[str, WorkMode] = {
    "remote": "remote",
    "hybrid": "hybrid",
    "on-site": "onsite",
    "onsite": "onsite",
}
PERIODS: dict[str, PayPeriod] = {"per-year-salary": "year", "per-month-salary": "month"}


def location_of(raw: RawJob) -> str | None:
    """A posting's location; a remote one's every location."""
    categories = raw.get("categories") or {}
    location: str | None = categories.get("location")
    if WORKPLACE.get(raw.get("workplaceType") or "") != "remote":
        return location
    return (
        " · ".join(dict.fromkeys(filter(None, [location, *(categories.get("allLocations") or [])]))) or None
    )


class Lever(BoardAdapter):
    info = SourceInfo(
        id="lever",
        name="Lever",
        homepage="https://www.lever.co",
        terms_url="https://github.com/lever/postings-api",
        legality="official_api",
        legal_basis=(
            "Lever documents published postings as publicly viewable and readable by third parties. One "
            "call per company per fetch, read only."
        ),
        attribution="Link every listing to the company's own Lever posting.",
        # Lever limits only application POSTs; a conservative default for reads.
        rate_limit_per_minute=60,
        ats="lever",
        feed_interval=timedelta(hours=6),
        date_kind="created",
    )

    @staticmethod
    def _hosts(company: Company) -> list[str]:
        return [HOSTS[company.region]] if company.region else list(HOSTS.values())

    async def _postings(self, host: str, slug: str, skip: int) -> list[RawJob] | None:
        params = {"mode": "json", "limit": PAGE_SIZE, "skip": skip}
        return await self.fetch_json(f"{host}/v0/postings/{slug}", params)

    async def search(self, query: SearchQuery) -> list[RawJob]:
        company = self.board(query.company)
        for host in self._hosts(company):
            postings = await self._postings(host, company.slug, 0)
            if postings is None:
                continue
            page = postings
            while len(page) == PAGE_SIZE and self.client.budget_left():
                try:
                    page = await self._postings(host, company.slug, len(postings)) or []
                except (TimeoutError, RateLimited):  # keep the pages already fetched
                    break
                postings += page
            return postings
        raise SourceError(f"no Lever board named {company.slug!r}")

    async def get(self, source_id: str, ctx: NormaliseContext) -> RawJob | None:
        company = self.board(ctx.query.company)
        for host in self._hosts(company):
            posting: RawJob | None = await self.fetch_json(f"{host}/v0/postings/{company.slug}/{source_id}")
            if posting is not None:
                return posting
        return None

    @staticmethod
    def _page_text(raw: RawJob) -> str:
        """What the hosted page shows: the body, each list (heading, then `- ` items), the closing text."""
        parts = [raw.get("descriptionPlain") or ""]
        for section in raw.get("lists") or []:
            parts += [section.get("text") or "", html_to_text(section.get("content") or "")]
        parts.append(raw.get("additionalPlain") or "")
        return "\n".join(part for part in parts if part)

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        categories = raw.get("categories") or {}
        # Hourly or other pay is left unstated.
        salary = raw.get("salaryRange") or {}
        period: PayPeriod = PERIODS.get(salary.get("interval", ""), "unknown")
        salary = salary if period != "unknown" else {}
        workplace = WORKPLACE.get(raw.get("workplaceType") or "", "unknown")
        return Job(
            source=self.info.id,
            source_id=raw["id"],
            url=raw["hostedUrl"],
            title=raw["text"],
            company=self.employer_hint(raw, ctx),
            location=location_of(raw),
            country=raw.get("country"),
            remote=workplace,
            hiring_region=stated_region(categories.get("location")) if workplace == "remote" else None,
            salary_min=salary.get("min"),
            salary_max=salary.get("max"),
            currency=salary.get("currency"),
            pay_period=period,
            employment_type=categories.get("commitment"),
            posted_at=datetime.fromtimestamp(raw["createdAt"] / 1000, UTC).date(),
            raw=raw,
            description=self._page_text(raw),
        )
