"""Lever postings API: one company's public career board per call, global or EU host."""

from datetime import UTC, datetime, timedelta
from http import HTTPStatus

from wwft.sources import (
    Job,
    NormaliseContext,
    RawJob,
    SearchQuery,
    SourceAdapter,
    SourceError,
    SourceInfo,
    WorkMode,
    stated_region,
    work_mode_note,
)

HOSTS = {"global": "https://api.lever.co", "eu": "https://api.eu.lever.co"}
WORKPLACE: dict[str, WorkMode] = {
    "remote": "remote",
    "hybrid": "hybrid",
    "on-site": "onsite",
    "onsite": "onsite",
}


class Lever(SourceAdapter):
    info = SourceInfo(
        id="lever",
        name="Lever career pages",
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
    )

    async def search(self, query: SearchQuery) -> list[RawJob]:
        if query.company is None:
            raise SourceError("Lever needs a company board")
        region = query.company.region
        for host in [HOSTS[region]] if region else HOSTS.values():
            response = await self.client.get(
                f"{host}/v0/postings/{query.company.slug}", params={"mode": "json"}
            )
            if response.status_code != HTTPStatus.NOT_FOUND:
                response.raise_for_status()
                postings: list[RawJob] = response.json()
                return postings
        raise SourceError(f"no Lever board named {query.company.slug!r}")

    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        categories = raw.get("categories") or {}
        # Only a yearly range compares with a yearly floor; hourly or monthly pay is left unstated.
        salary = raw.get("salaryRange") or {}
        salary = salary if salary.get("interval") == "per-year-salary" else {}
        workplace = WORKPLACE.get(raw.get("workplaceType") or "", "unknown")
        return Job(
            source=self.info.id,
            source_id=raw["id"],
            url=raw["hostedUrl"],
            title=raw["text"],
            company=ctx.company.name if ctx.company else None,
            location=categories.get("location"),
            country=raw.get("country"),
            remote=workplace,
            hiring_region=stated_region(categories.get("location")) if workplace == "remote" else None,
            work_mode_note=work_mode_note(categories.get("location")) if workplace == "remote" else None,
            salary_min=salary.get("min"),
            salary_max=salary.get("max"),
            currency=salary.get("currency"),
            employment_type=categories.get("commitment"),
            posted_at=datetime.fromtimestamp(raw["createdAt"] / 1000, UTC).date(),
            raw=raw,
            description=raw.get("descriptionPlain") or "",
        )
