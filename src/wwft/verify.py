"""Verification (P1.6): whether each of the best results is still open, as a category with its evidence.

In order: the employer's ATS board, then a page check of the employer's own job page, then the
sources' dates. Every step becomes a sentence of the job's explanation; nothing is assumed open.
An aggregator's page never counts, and no adzuna.* page is ever fetched (its terms forbid it).
"""

import asyncio
import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import reduce
from http import HTTPStatus
from typing import Any, Literal, get_args
from urllib.parse import urlsplit

import httpx

from wwft import config, jobs
from wwft.budget import Budget, RecordingClient, open_http
from wwft.claims import normalize
from wwft.companies import legal_forms, normalize_company
from wwft.db import now
from wwft.employers import Employer, ats_of, links, site_name
from wwft.extraction.vocabulary import any_of
from wwft.messages import Message, t
from wwft.packs import Company, PageWords, union_words
from wwft.pipeline import Candidate, PipelineContext
from wwft.settings import ShownVerification, Store, active_packs, current, watched_boards
from wwft.sources import (
    Job,
    NormaliseContext,
    RateLimited,
    SearchQuery,
    SourceInfo,
    discover_sources,
    html_to_text,
)

Category = ShownVerification | Literal["probably_closed", "closed"]
ORDER: tuple[Category, ...] = (*get_args(ShownVerification), "probably_closed", "closed")
RECHECK = timedelta(hours=24)
CHECK_SECONDS = 10
PAGE_CHECKS_PER_MINUTE = 6  # per site
CORE_PAGE_WORDS = PageWords(
    apply=["apply", "apply now", "apply for this job", "submit your application", "bewerben", "postuler"],
    closed=[
        "job not found", "no longer available", "no longer accepting applications",
        "position has been filled", "this job has expired", "job has been closed",
    ],
)  # fmt: skip
_LOGIN = re.compile(r"log-?in|sign-?in|accedi|/auth", re.IGNORECASE)


@dataclass(frozen=True)
class Verification:
    category: Category
    method: Message
    steps: list[Message]
    checked_at: str

    def label(self) -> str:
        return label(self.category)

    def method_text(self) -> str:
        return t(
            "verify.method_at", "{method}, {time}", method=self.method.render(), time=self.checked_at[:16]
        )

    def explanation(self) -> str:
        return " ".join(step.render() for step in self.steps)


def label(category: Category) -> str:
    match category:
        case "verified_ats":
            return t("verify.verified_ats", "Verified by ATS API")
        case "verified_page":
            return t("verify.verified_page", "Verified by page check")
        case "likely_open":
            return t("verify.likely_open", "Likely open")
        case "unverifiable":
            return t("verify.unverifiable", "Unverifiable")
        case "probably_closed":
            return t("verify.probably_closed", "Probably closed")
        case "closed":
            return t("verify.closed", "Closed")


def _hint(category: Category) -> Message | None:
    """What would change the category."""
    match category:
        case "likely_open":
            return Message.of("verify.hint_open", "Open the link to confirm it yourself.")
        case "unverifiable":
            hint = "If you know its ATS board, add it to sources.companies (ats:slug); or open the link."
            return Message.of("verify.hint_unverifiable", hint)
        case "probably_closed" | "closed":
            return Message.of("verify.hint_closed", "If you know it is still open, ask to see it anyway.")
        case _:
            return None


def shown_fields(found: Verification | None) -> dict[str, str]:
    """What a result or get_job shows of a job's verification; one outside the checked top results is
    "not checked yet"."""
    if found is None:
        why = "Only the top results of each search are checked (verify.top_n)."
        return {
            "verification_category": t("verify.not_checked", "not checked yet"),
            "verification_explanation": t("verify.not_checked_why", why),
        }
    return {
        "verification_category": found.label(),
        "verification_method": found.method_text(),
        "verification_explanation": found.explanation(),
    }


def save(conn: sqlite3.Connection, job_id: int, found: Verification) -> None:
    with conn:
        conn.execute(
            "INSERT INTO verifications (job_id, category, method, explanation, checked_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(job_id) DO UPDATE SET category = excluded.category, "
            "method = excluded.method, explanation = excluded.explanation, checked_at = excluded.checked_at",
            (
                job_id,
                found.category,
                json.dumps(asdict(found.method)),
                json.dumps([asdict(step) for step in found.steps]),
                found.checked_at,
            ),
        )


def stored(
    conn: sqlite3.Connection, ids: set[int], since: timedelta | None = RECHECK
) -> dict[int, Verification]:
    """Each job's latest verification; with `since`, only one checked within it."""
    marks = ",".join("?" * len(ids))
    oldest = (datetime.now(UTC) - since).isoformat() if since else ""
    rows = conn.execute(
        f"SELECT * FROM verifications WHERE job_id IN ({marks}) AND checked_at >= ?", [*ids, oldest]
    )
    return {
        row["job_id"]: Verification(
            row["category"],
            Message.stored(json.loads(row["method"])),
            [Message.stored(step) for step in json.loads(row["explanation"])],
            row["checked_at"],
        )
        for row in rows
    }


def _words(words: list[str]) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w)(?:{any_of(normalize(word) for word in words)})(?!\w)")


@dataclass
class Checker:
    store: Store
    http: httpx.AsyncClient
    sources: dict[str, SourceInfo]
    boards: list[Company]
    forms: frozenset[str]
    words: PageWords
    today: date
    fetched: dict[tuple[str, str], set[int]] = field(default_factory=dict)

    def _days(self, name: str) -> timedelta:
        return timedelta(days=current(self.store.conn, name))

    async def check(self, job: dict[str, Any]) -> Verification:
        employer: Employer = job["employer"]
        steps = [employer.how]
        found = (
            await self._ats(job, steps) or await self._page(job, employer, steps) or self._dates(job, steps)
        )
        category, method = found
        if hint := _hint(category):
            steps.append(hint)
        return Verification(category, method, steps, now())

    def _listed(self, source: str, scope: str) -> set[int]:
        if (source, scope) not in self.fetched:
            self.fetched[source, scope] = jobs.current_job_ids(self.store.conn, source, scope)
        return self.fetched[source, scope]

    async def _ats(self, job: dict[str, Any], steps: list[Message]) -> tuple[Category, Message] | None:
        for item in job["listings"]:
            info = self.sources.get(item["source"])
            if not (info and info.ats):
                continue
            values = {"ats": info.name, "board": item["scope"]}
            method = Message.of("verify.method_ats", "{ats} API", ats=info.name)
            if job["id"] in self._listed(item["source"], item["scope"]):
                steps.append(
                    Message.of(
                        "verify.ats_listed", "It is in the open list of {ats} board {board}.", **values
                    )
                )
                return "verified_ats", method
            live = await self._is_live(info, item)
            if live is not None:
                if live:
                    steps.append(
                        Message.of("verify.ats_live", "{ats} board {board} still lists it.", **values)
                    )
                    return "verified_ats", method
                steps.append(
                    Message.of("verify.ats_gone", "{ats} board {board} no longer lists it.", **values)
                )
                return "closed", method
            steps.append(
                Message.of(
                    "verify.ats_unknown", "{ats} board {board} couldn't say whether it is open.", **values
                )
            )
        return None

    async def _is_live(self, info: SourceInfo, item: dict[str, Any]) -> bool | None:
        board = next((b for b in self.boards if b.ats == info.ats and b.slug == item["scope"]), None)
        installed = discover_sources().get(info.id)
        if board is None or installed is None:
            return None
        rate = current(self.store.conn, "sources.rate_limits").get(info.id, info.rate_limit_per_minute)
        client = RecordingClient(
            self.http, Budget(self.store.conn, info.id, rate), item["scope"], CHECK_SECONDS, 2 * CHECK_SECONDS
        )
        adapter = installed.adapter(config.source_keys(self.store.paths, info.id, info.key_fields), client)
        listing = Job(source=info.id, source_id=item["source_id"], url=item["url"], title="")
        return await adapter.is_live(listing, NormaliseContext(SearchQuery(company=board), company=board))

    def _page_urls(self, job: dict[str, Any], employer: Employer) -> list[str]:
        """The employer's own pages for the job: its ATS posting, or links in the ad to its ATS or site."""
        aggregators = {site_name(info.homepage) for info in self.sources.values() if not info.ats} | {
            "adzuna"
        }
        own = normalize_company(employer.name, self.forms).replace(" ", "") if employer.name else None
        ats = [
            item["url"] for item in job["listings"] if (info := self.sources.get(item["source"])) and info.ats
        ]
        found = []
        for url in [*ats, *links(job["description"])]:
            name = site_name(url)
            if name not in aggregators and (ats_of(url) or name.replace("-", "") == own) and url not in found:
                found.append(url)
        return found

    async def _page(
        self, job: dict[str, Any], employer: Employer, steps: list[Message]
    ) -> tuple[Category, Message] | None:
        urls = self._page_urls(job, employer)
        for name in dict.fromkeys(
            known[0].name for url in urls if (known := ats_of(url)) and not known[0].ats
        ):
            steps.append(Message.of("verify.ats_no_api", "ATS: {ats}, no public API.", ats=name))
        if not urls:
            steps.append(Message.of("verify.no_page", "No ATS board or employer page links to it."))
            return None
        url = urls[0]
        site = urlsplit(url).hostname or ""
        budget = Budget(self.store.conn, f"page:{site}", PAGE_CHECKS_PER_MINUTE)
        client = RecordingClient(self.http, budget, "verify", CHECK_SECONDS, 2 * CHECK_SECONDS)
        try:
            response = await client.get(url)
        except RateLimited:
            steps.append(
                Message.of(
                    "verify.page_busy",
                    "Page {url} not checked: {site} was checked often just now.",
                    url=url,
                    site=site,
                )
            )
            return None
        except (httpx.HTTPError, TimeoutError) as exc:
            steps.append(
                Message.of(
                    "verify.page_failed",
                    "Page {url} couldn't be read ({error}).",
                    url=url,
                    error=type(exc).__name__,
                )
            )
            return None
        return self._read(job, url, response, steps)

    def _read(
        self, job: dict[str, Any], url: str, response: httpx.Response, steps: list[Message]
    ) -> tuple[Category, Message] | None:
        method = Message.of("verify.method_page", "page check")
        status, final = response.status_code, str(response.url)
        if status in (HTTPStatus.NOT_FOUND, HTTPStatus.GONE):
            steps.append(Message.of("verify.page_gone", "Page {url}: HTTP {status}.", url=url, status=status))
            return "closed", method
        if status != HTTPStatus.OK or _LOGIN.search(urlsplit(final).path):
            steps.append(
                Message.of(
                    "verify.page_unreadable",
                    "Page {url} couldn't be read (HTTP {status}).",
                    url=url,
                    status=status,
                )
            )
            return None
        if response.history and _generic(url, final):
            steps.append(
                Message.of(
                    "verify.page_redirect",
                    "Page {url} sends you to {final}, a general careers page.",
                    url=url,
                    final=final,
                )
            )
            return "closed", method
        text = normalize(html_to_text(response.text))
        if closed := _words(self.words.closed).search(text):
            steps.append(
                Message.of("verify.page_closed", "Page {url} says the job is closed", closed[0], url=url)
            )
            return "closed", method
        if not set(re.findall(r"\w{3,}", normalize(job["title"]))) <= set(re.findall(r"\w+", text)):
            steps.append(
                Message.of(
                    "verify.page_no_job",
                    "Page {url}: HTTP 200, but the job isn't in its text (it may load with JavaScript).",
                    url=url,
                )
            )
            return None
        if _words(self.words.apply).search(text):
            steps.append(
                Message.of("verify.page_open", "Page {url} shows the job and a way to apply.", url=url)
            )
            return "verified_page", method
        steps.append(
            Message.of("verify.page_no_apply", "Page {url} shows the job but no way to apply.", url=url)
        )
        return ("likely_open", method) if not self._unseen(job) else None

    def _unseen(self, job: dict[str, Any]) -> str | None:
        """The day a source last listed the job, when that is longer ago than verify.unseen_days."""
        last = max(item["last_seen_at"] for item in job["listings"])
        return (
            last[:10]
            if datetime.fromisoformat(last) < datetime.now(UTC) - self._days("verify.unseen_days")
            else None
        )

    def _dates(self, job: dict[str, Any], steps: list[Message]) -> tuple[Category, Message]:
        method = Message.of("verify.method_dates", "the sources' dates")
        if day := self._unseen(job):
            steps.append(Message.of("verify.unseen", "No source has listed it since {date}.", date=day))
            return "probably_closed", method
        first = jobs.age_day(job)
        if date.fromisoformat(first) < self.today - self._days("verify.max_age_days"):
            steps.append(Message.of("verify.old", "Its earliest date, {date}, is long past.", date=first))
            return "probably_closed", method
        return "unverifiable", method


def _generic(requested: str, final: str) -> bool:
    """A redirect up to a shorter path: the careers or home page instead of the job."""
    depth = [len([part for part in urlsplit(url).path.split("/") if part]) for url in (requested, final)]
    return depth[1] < depth[0]


def _recruiter_copies(shown: list[Candidate]) -> list[Candidate]:
    """A recruiter-of-record service posts one copy per country, each open only to its residents; the
    copies still shown are open to you, and are listed as one job (04, Recruiter-of-record copies)."""
    first: dict[tuple[str, str], Candidate] = {}
    kept = []
    for c in shown:
        agency = c.job["employer"].agency
        key = (
            (normalize(agency), normalize(c.job["title"])) if agency and c.job["remote"] == "remote" else None
        )
        if key in first:
            first[key].job["listings"] += c.job["listings"]
            continue
        if key:
            first[key] = c
        kept.append(c)
    return kept


def _verdict(found: Verification | None, minimum: ShownVerification) -> Message | None:
    """Closed and probably closed jobs are set aside, and those below min_verification; a job not
    checked is below any minimum stronger than unverifiable."""
    below = Message.of("job.below_min_verification", "below your minimum verification")
    if found is None:
        return None if minimum == "unverifiable" else below
    if found.category == "closed":
        return Message.of("job.closed", "closed")
    if found.category == "probably_closed":
        return Message.of("job.probably_closed", "probably closed")
    return below if ORDER.index(found.category) > ORDER.index(minimum) else None


async def verify_stage(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    """Verify the top results (verify.top_n, in score order); others keep a recent check or stay unchecked."""
    conn = ctx.store.conn
    earlier = [c for c in candidates if c.set_aside]
    shown = _recruiter_copies([c for c in candidates if not c.set_aside])
    found = stored(conn, {c.job["id"] for c in shown})
    due = [c for c in shown[: current(conn, "verify.top_n")] if c.job["id"] not in found]
    if due:
        packs = active_packs(conn)
        words = reduce(union_words, (pack.page_words for pack in packs), CORE_PAGE_WORDS)
        async with open_http(CHECK_SECONDS) as http:
            checker = Checker(
                ctx.store,
                http,
                ctx.sources,
                watched_boards(conn, packs),
                legal_forms(packs),
                words,
                ctx.judge.today,
            )
            async with asyncio.TaskGroup() as group:
                running = {c.job["id"]: group.create_task(checker.check(c.job)) for c in due}
        for job_id, task in running.items():
            found[job_id] = task.result()
            save(conn, job_id, found[job_id])
    minimum = ctx.filters.min_verification or current(conn, "min_verification")
    for c in shown:
        c.job["verification"] = found.get(c.job["id"])
        c.set_aside = _verdict(c.job["verification"], minimum)
    return sorted(shown, key=_group) + earlier


def _group(candidate: Candidate) -> int:
    """Results are grouped by category, strongest first, then those not checked; score order within."""
    found: Verification | None = candidate.job["verification"]
    return ORDER.index(found.category) if found else len(ORDER)
