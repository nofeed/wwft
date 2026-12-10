"""What the ATS adapters share: one company's public career board per call."""

from typing import ClassVar

from wwft.packs import Company
from wwft.sources import Job, NormaliseContext, RawJob, SourceAdapter, SourceError


class BoardAdapter(SourceAdapter):
    # The raw field naming the employer, when the ATS gives one; else the board's name from the pack.
    employer_key: ClassVar[str | None] = None

    def board(self, company: Company | None) -> Company:
        if company is None:
            raise SourceError(f"{self.info.name} needs a company board")
        return company

    def employer_hint(self, raw: RawJob, ctx: NormaliseContext) -> str | None:
        named = raw.get(self.employer_key) if self.employer_key else None
        return str(named) if named else ctx.company.name if ctx.company else None

    async def is_live(self, job: Job, ctx: NormaliseContext) -> bool | None:
        return await self.get(job.source_id, ctx) is not None
