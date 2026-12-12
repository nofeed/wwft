"""Employer resolution (P1.5 steps 1 to 4): who is behind each job, how sure wwft is, and why.

Cheap, certain signals first: your correction, an agency's post, the employer's own ATS board, an ATS
link or a domain in the ad, your alias for the posted name. Never a guess: what isn't confirmed is
"likely" (the posted name) or "unknown" (an agency's post that names no client).
"""

import re
import sqlite3
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple
from urllib.parse import urlsplit

from wwft import jobs
from wwft.claims import normalize
from wwft.companies import legal_forms, normalize_company
from wwft.db import now
from wwft.extraction import company_name
from wwft.extraction.agency import agency_signals
from wwft.extraction.employer import company_of, employer_and_agency
from wwft.messages import Message, t
from wwft.packs import Company, MarketPack, place_names
from wwft.pipeline import Candidate, PipelineContext
from wwft.settings import SettingError, Store, active_packs, watched_boards
from wwft.sources import SourceInfo

Confidence = Literal["confirmed", "likely", "unknown"]
Corrected = Literal["confirmed", "likely"]


class AtsUrl(NamedTuple):
    name: str
    ats: str | None  # the adapter's ats id when wwft reads this ATS's public API
    pattern: re.Pattern[str]  # group 1 is the board's slug when the URL carries it


ATS_URLS = (
    AtsUrl("Greenhouse", "greenhouse", re.compile(r"(?:boards|job-boards)\.greenhouse\.io/([\w-]+)")),
    AtsUrl("Lever", "lever", re.compile(r"jobs(?:\.eu)?\.lever\.co/([\w.-]+)")),
    AtsUrl("Workable", "workable", re.compile(r"apply\.workable\.com/([\w-]+)")),
    AtsUrl("inRecruiting", None, re.compile(r"intervieweb\.it|inrecruiting\.")),
    AtsUrl("Altamira", None, re.compile(r"altamira\w*\.(?:com|it|net)")),
    AtsUrl("SAP SuccessFactors", None, re.compile(r"successfactors\.|jobs\.sap\.com")),
    AtsUrl("Workday", None, re.compile(r"myworkday(?:jobs|site)\.com")),
)
_URL = re.compile(r"https?://[^\s<>\"'()\[\]]+")
_EMAIL = re.compile(r"[\w.+-]+@((?:[\w-]+\.)+[a-z]{2,})", re.IGNORECASE)
_SECOND_LEVEL = frozenset({"co", "com", "org", "net", "gov", "ac", "edu"})


def ats_of(url: str) -> tuple[AtsUrl, str | None] | None:
    """The ATS a URL belongs to, and the board slug it names."""
    for known in ATS_URLS:
        if match := known.pattern.search(url.lower()):
            return known, match.group(1) if known.pattern.groups else None
    return None


def links(text: str) -> list[str]:
    return [match[0].rstrip(".,;:") for match in _URL.finditer(text)]


def site_name(url_or_host: str) -> str:
    """The registered name of a site: acme for careers.acme.it, acme.co.uk or https://www.acme.com/jobs."""
    host = urlsplit(url_or_host).hostname if "//" in url_or_host else url_or_host
    labels = (host or "").lower().split(".")
    if len(labels) >= 3 and labels[-2] in _SECOND_LEVEL:
        return labels[-3]
    return labels[-2] if len(labels) >= 2 else labels[0]


@dataclass(frozen=True)
class Employer:
    name: str | None
    confidence: Confidence
    how: Message  # the step that decided it, a sentence of the verification explanation
    agency: str | None = None  # the agency that posted it, which recruits for the employer

    def company(self) -> str | None:
        """What a result shows as the company: the employer, or "client not named" for an agency's post."""
        if self.name or not self.agency:
            return self.name
        return t("employer.client_not_named", "client not named")

    def shown_fields(self) -> dict[str, str | None]:
        return {"company": self.company(), "employer_confidence": self.label().render()}

    def label(self) -> Message:
        values = {"name": self.name, "agency": self.agency}
        match self.confidence, self.agency:
            case "confirmed", _:
                return Message.of("employer.confirmed", "confirmed")
            case "likely", None:
                return Message.of("employer.likely", "likely: {name}", **values)
            case "likely", _:
                return Message.of("employer.likely_via", "likely: {name}, via {agency}", **values)
            case _, None:
                return Message.of("employer.unknown", "employer unknown")
            case _:
                return Message.of(
                    "employer.agency_unknown", "agency post, employer unknown, via {agency}", **values
                )


def agency_employer(job: dict[str, Any]) -> Employer | None:
    """An agency's post: the client it names is likely the employer; one it doesn't name is unknown."""
    text, posted = f"{job['title']}\n{job['description']}", company_name(job)
    client, agency = employer_and_agency(text, posted)
    authorised = next((s for s in agency_signals(text) if s.value == "authorisation_line"), None)
    name = agency.value if agency else posted if authorised else None
    if name is None:
        return None
    quote = authorised.quote if authorised else None
    if agency and client:  # without an agency, lane B reads the poster as the employer
        how = Message.of(
            "employer.agency_client",
            "Agency post by {agency}; the ad names the client {name}.",
            quote,
            agency=name,
            name=client.value,
        )
        return Employer(client.value, "likely", how, name)
    how = Message.of(
        "employer.agency_post", "Agency post by {agency}; the ad doesn't name the client.", quote, agency=name
    )
    return Employer(None, "unknown", how, name)


@dataclass(frozen=True)
class Resolver:
    forms: frozenset[str]
    boards: list[Company]
    sources: dict[str, SourceInfo]
    by_job: dict[int, sqlite3.Row]  # your corrections, the latest per job
    by_alias: dict[str, sqlite3.Row]  # and per posted name

    @classmethod
    def load(
        cls, conn: sqlite3.Connection, packs: list[MarketPack], sources: dict[str, SourceInfo]
    ) -> "Resolver":
        rows = conn.execute("SELECT * FROM employer_corrections ORDER BY id").fetchall()
        return cls(
            legal_forms(packs),
            watched_boards(conn, packs),
            sources,
            {row["job_id"]: row for row in rows},
            {row["alias_key"]: row for row in rows if row["alias_key"]},
        )

    def key(self, name: str) -> str:
        return normalize_company(name, self.forms)

    def resolve(self, job: dict[str, Any]) -> Employer:
        if fixed := self.by_job.get(job["id"]):
            how = Message.of(
                "employer.corrected",
                "Employer set by you: {name} ({reason}).",
                name=fixed["company"],
                reason=fixed["reason"],
            )
            return Employer(fixed["company"], fixed["confidence"], how)
        if agency := agency_employer(job):
            return agency
        name = company_of(f"{job['title']}\n{job['description']}", company_name(job))  # lane B's reading
        if not name:
            return Employer(None, "unknown", Message.of("employer.none", "The ad names no company."))
        if alias := self.by_alias.get(self.key(name)):
            how = Message.of(
                "employer.alias",
                "Employer {name}: your correction for jobs posted as {posted}.",
                name=alias["company"],
                posted=name,
            )
            return Employer(alias["company"], alias["confidence"], how)
        return self._confirmed(job, name) or self._posted(job, name)

    def _posted(self, job: dict[str, Any], name: str) -> Employer:
        source = job["listings"][0]["source"] if job["listings"] else ""
        info = self.sources.get(source)
        how = Message.of(
            "employer.posted",
            "Employer {name} as posted on {source}, not confirmed by an ATS board or domain.",
            name=name,
            source=info.name if info else source,
        )
        return Employer(name, "likely", how)

    def _confirmed(self, job: dict[str, Any], name: str) -> Employer | None:
        """Confirmed by the employer's own ATS board, an ATS link to its board, or a link to its domain."""
        ats = next(
            (info for item in job["listings"] if (info := self.sources.get(item["source"])) and info.ats),
            None,
        )
        if ats:
            how = Message.of(
                "employer.ats_board",
                "Employer {name} confirmed: listed on its own {ats} board.",
                name=name,
                ats=ats.name,
            )
            return Employer(name, "confirmed", how)
        compact = self.key(name).replace(" ", "")
        found = links(job["description"])
        for url in found:
            known = ats_of(url)
            if known and known[1] and self._board_is(known[0], known[1], name, compact):
                how = Message.of(
                    "employer.ats_link",
                    "Employer {name} confirmed: the ad links to its {ats} board {slug}.",
                    name=name,
                    ats=known[0].name,
                    slug=known[1],
                )
                return Employer(name, "confirmed", how)
        domains = [urlsplit(url).hostname or "" for url in found] + _EMAIL.findall(job["description"])
        for domain in domains:
            if site_name(domain).replace("-", "") == compact:
                how = Message.of(
                    "employer.domain",
                    "Employer {name} confirmed: the ad links to its domain {domain}.",
                    name=name,
                    domain=domain,
                )
                return Employer(name, "confirmed", how)
        return None

    def _board_is(self, ats: AtsUrl, slug: str, name: str, compact: str) -> bool:
        if slug.replace("-", "") == compact:
            return True
        return any(
            b.ats == ats.ats and b.slug.lower() == slug and self.key(b.name) == self.key(name)
            for b in self.boards
        )


def _is_ats(job: dict[str, Any], sources: dict[str, SourceInfo]) -> bool:
    return any((info := sources.get(item["source"])) and info.ats for item in job["listings"])


def _same_place(job: dict[str, Any], other: dict[str, Any], packs: list[MarketPack]) -> bool:
    if not job["location"] or not other["location"]:
        return True
    return bool(place_names(job["location"], packs) & place_names(other["location"], packs))


def trace_to_ats(candidates: list[Candidate], resolver: Resolver, packs: list[MarketPack]) -> list[Candidate]:
    """An aggregator's job found on its employer's ATS board joins that job: the ATS text and link then
    stand for it, and the aggregator stays as "found via"."""

    def twin_key(job: dict[str, Any]) -> tuple[str, str] | None:
        employer: Employer = job["employer"]
        return (resolver.key(employer.name), normalize(job["title"])) if employer.name else None

    boards: dict[tuple[str, str], list[Candidate]] = {}
    for c in candidates:
        if _is_ats(c.job, resolver.sources) and (key := twin_key(c.job)):
            boards.setdefault(key, []).append(c)
    kept = []
    for c in candidates:
        key = None if _is_ats(c.job, resolver.sources) else twin_key(c.job)
        twin = (
            next((b for b in boards.get(key, []) if _same_place(b.job, c.job, packs)), None) if key else None
        )
        if twin:
            twin.job["listings"] += c.job["listings"]
        else:
            kept.append(c)
    return kept


async def employer_stage(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    packs = active_packs(ctx.store.conn)
    resolver = Resolver.load(ctx.store.conn, packs, ctx.sources)
    for c in candidates:
        c.job["employer"] = resolver.resolve(c.job)
    return trace_to_ats(candidates, resolver, packs)


def set_company(
    store: Store, job_id: int, company: str, confidence: Corrected, reason: str
) -> dict[str, Any]:
    """Record who is behind a job; for a job not posted by an agency, every job posted under the same
    name gets it too (the alias table)."""
    found = jobs.load_jobs(store.conn, {job_id})
    if not found:
        raise SettingError(t("employer.no_job", "no job with id {job_id}", job_id=job_id))
    job = found[0]
    posted = company_name(job)
    forms = legal_forms(active_packs(store.conn))
    alias = "" if not posted or agency_employer(job) else normalize_company(posted, forms)
    with store.conn:
        store.conn.execute(
            "INSERT INTO employer_corrections (job_id, alias_key, company, confidence, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (job_id, alias, company, confidence, reason, now()),
        )
    applies = (
        t("employer.applies_alias", "this job and every job posted as {posted}", posted=posted)
        if alias
        else t("employer.applies_job", "this job only")
    )
    return {"job_id": job_id, "company": company, "confidence": confidence, "applies_to": applies}
