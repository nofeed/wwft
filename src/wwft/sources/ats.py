"""What the ATS adapters share: one company's public career board per call."""

from http import HTTPStatus
from typing import Any, ClassVar

from wwft.packs import Company
from wwft.sources import (
    SOURCE_ERRORS,
    Job,
    NormaliseContext,
    RawJob,
    SourceAdapter,
    SourceError,
    checked,
)


class BoardAdapter(SourceAdapter):
    # The raw field naming the employer, when the ATS gives one; else the board's name from the pack.
    employer_key: ClassVar[str | None] = None

    def board(self, company: Company | None) -> Company:
        if company is None:
            raise SourceError(f"{self.info.name} needs a company board")
        return company

    async def fetch_json(self, url: str, params: dict[str, Any] | None = None) -> Any | None:
        """The JSON at url; None on a 404. A rate limit or another HTTP error raises."""
        response = await self.client.get(url, params=params)
        return None if response.status_code == HTTPStatus.NOT_FOUND else checked(response).json()

    def employer_hint(self, raw: RawJob, ctx: NormaliseContext) -> str | None:
        named = raw.get(self.employer_key) if self.employer_key else None
        return str(named) if named else ctx.query.company.name if ctx.query.company else None

    async def is_live(self, job: Job, ctx: NormaliseContext) -> bool | None:
        try:
            return await self.get(job.source_id, ctx) is not None
        except SOURCE_ERRORS:  # the board can't say: neither live nor gone
            return None
