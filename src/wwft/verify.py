"""Verification (P1.6): whether each of the best results is still open, as a category with its evidence.

In order: the employer's ATS board, then a page check of the employer's own job page, then the
sources' dates. Every step becomes a sentence of the job's explanation; nothing is assumed open.
An aggregator's page never counts, and no adzuna.* page is ever fetched (its terms forbid it).
"""

import asyncio
import ipaddress
import json
import re
import socket
import sqlite3
import zlib
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from http import HTTPStatus
from typing import Any, Literal, NamedTuple, get_args
from urllib.parse import urlsplit

import httpcore
import httpx

from wwft import config, jobs
from wwft.budget import Budget, RecordingClient, open_http, source_budget
from wwft.claims import normalize
from wwft.db import now
from wwft.employers import Employer, Resolver, ats_listings, ats_of, host, links, site_name
from wwft.extraction.vocabulary import any_of, whole
from wwft.messages import Message, t
from wwft.packs import PageWords, union_words
from wwft.pipeline import Candidate, PipelineContext
from wwft.settings import ShownVerification, Store, active_packs, current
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
PAGE_CHECKS_PER_MINUTE = 6  # per host
MAX_HOPS = 5
PAGE_BYTES = 2_000_000
TRANSIENT = frozenset({"verify.page_busy", "verify.page_failed"})  # a check that didn't happen isn't kept
CORE_PAGE_WORDS = PageWords(
    apply=["apply", "apply now", "apply for this job", "submit your application", "bewerben", "postuler"],
    closed=[
        "job not found", "no longer available", "no longer accepting applications",
        "position has been filled", "this job has expired", "job has been closed",
    ],
)  # fmt: skip
_LOGIN = re.compile(r"(?:^|/)(?:log-?in|sign-?in|accedi|auth)(?:/|$)", re.IGNORECASE)
_META_CHARSET = re.compile(rb"""<meta[^>]{0,200}?charset\s*=\s*["']?([\w-]+)""", re.IGNORECASE)
# Why a page couldn't be read: network, a URL or host name httpx or IDNA refuses, a broken gzip body.
UNREAD = (httpx.HTTPError, httpx.InvalidURL, TimeoutError, socket.gaierror, UnicodeError, zlib.error)
_WBITS = {"gzip": 16 + zlib.MAX_WBITS, "deflate": zlib.MAX_WBITS}  # the encodings asked for
_CONTROLS = re.compile(r"<(a|button)\b[^>]{0,2000}>(.{0,500}?)</\1\s*>", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class Verification:
    category: Category
    method: Message
    steps: list[Message]  # after the employer's step, which is rendered from the current resolution
    checked_at: str

    def label(self) -> str:
        return label(self.category)

    def method_text(self) -> str:
        return t(
            "verify.method_at",
            "{method}, checked {day}",
            method=self.method.render(),
            day=jobs.short_day(self.checked_at),
        )

    def explanation(self, employer: Employer) -> str:
        return " ".join(step.render() for step in [employer.how, *self.steps])


class Page(NamedTuple):
    url: str  # the page actually read, after redirects
    status: int
    markup: str
    moved: bool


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


def shown_fields(found: Verification | None, employer: Employer) -> dict[str, str]:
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
        "verification_explanation": found.explanation(employer),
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
        f"SELECT * FROM verifications WHERE job_id IN ({marks}) AND checked_at >= ?",  # noqa: S608 - only ? marks are added
        [*ids, oldest],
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
    return re.compile(whole(any_of(normalize(word) for word in words)))


def _private(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    return not ip.is_global or ip.is_multicast or ip.is_reserved


async def _body(response: httpx.Response, encoding: str) -> bytes | None:
    """The page's bytes, decompressed; None past PAGE_BYTES."""
    inflate = zlib.decompressobj(_WBITS[encoding]) if encoding in _WBITS else None
    body = bytearray()
    async for chunk in response.aiter_raw():
        body += inflate.decompress(chunk, PAGE_BYTES + 1 - len(body)) if inflate else chunk
        if len(body) > PAGE_BYTES:
            return None
    return bytes(body)


def _decode(response: httpx.Response, body: bytes) -> str:
    """The page's text in its charset: the header's, else its <meta>'s, else UTF-8."""
    meta = _META_CHARSET.search(body[:2048])
    for charset in (response.charset_encoding, meta and meta[1].decode("ascii")):
        if charset:
            try:
                return body.decode(charset, errors="replace")
            except LookupError:  # a charset Python doesn't know
                continue
    return body.decode("utf-8", errors="replace")


class _PinnedBackend(httpcore.AsyncNetworkBackend):
    """Connects to a host only at the address its page check approved, so a second DNS answer can't
    move the request; TLS still checks the certificate against the host name."""

    def __init__(self, pins: dict[str, str]) -> None:
        self.pins = pins
        self.network = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        if host not in self.pins:
            raise httpcore.ConnectError(f"{host} was not checked")
        return await self.network.connect_tcp(self.pins[host], port, timeout, local_address, socket_options)

    async def sleep(self, seconds: float) -> None:
        await self.network.sleep(seconds)


def _pinned_transport(pins: dict[str, str]) -> httpx.AsyncHTTPTransport:
    transport = httpx.AsyncHTTPTransport()
    transport._pool = httpcore.AsyncConnectionPool(  # httpx takes no network backend of its own
        ssl_context=httpx.create_ssl_context(), network_backend=_PinnedBackend(pins)
    )
    return transport


@dataclass
class Checker:
    store: Store
    http: httpx.AsyncClient
    pages: httpx.AsyncClient  # connects only to the addresses in pins
    pins: dict[str, str]  # host: the public address its check approved
    resolver: Resolver
    closed: re.Pattern[str]  # the page words, compiled once per search
    apply: re.Pattern[str]
    today: date
    fetched: dict[tuple[str, str], set[int]] = field(default_factory=dict)

    async def check(self, job: dict[str, Any]) -> Verification:
        steps: list[Message] = []
        category, method = (
            await self._ats(job, steps) or await self._page(job, steps) or self._dates(job, steps)
        )
        if hint := _hint(category):
            steps.append(hint)
        return Verification(category, method, steps, now())

    def _listed(self, source: str, scope: str) -> set[int]:
        if (source, scope) not in self.fetched:
            self.fetched[source, scope] = jobs.current_job_ids(self.store.conn, source, scope)
        return self.fetched[source, scope]

    async def _ats(self, job: dict[str, Any], steps: list[Message]) -> tuple[Category, Message] | None:
        for item, info in ats_listings(job, self.resolver.sources):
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
        boards = self.resolver.boards
        board = next((b for b in boards if b.ats == info.ats and b.slug == item["scope"]), None)
        installed = discover_sources().get(info.id)
        if board is None or installed is None:
            return None
        budget = source_budget(self.store.conn, info, current(self.store.conn, "sources.rate_limits"))
        client = RecordingClient(self.http, budget, item["scope"], CHECK_SECONDS, 2 * CHECK_SECONDS)
        adapter = installed.adapter(config.source_keys(self.store.paths, info.id, info.key_fields), client)
        listing = Job(source=info.id, source_id=item["source_id"], url=item["url"], title="")
        return await adapter.is_live(listing, NormaliseContext(SearchQuery(company=board)))

    def _aggregator(self, url: str) -> bool:
        sites = {site_name(info.homepage) for info in self.resolver.sources.values() if not info.ats}
        return site_name(url) in sites

    def _own(self, url: str, name: str | None) -> bool:
        """An employer's own page: on its ATS board (any board of an ATS whose URL names none), or on a
        site carrying its name."""
        if known := ats_of(url):
            ats, slug = known
            return slug is None or bool(name and self.resolver.board_is(ats, slug, name))
        return bool(name and self.resolver.owns(name, site_name(url)))

    def _page_urls(self, job: dict[str, Any]) -> list[str]:
        """The employer's own pages for the job: its ATS posting, or links in the ad to its ATS or site."""
        name = job["employer"].name
        ats = [item["url"] for item, _ in ats_listings(job, self.resolver.sources)]
        found = []
        for url in [*ats, *links(job["description"])]:
            if self._own(url, name) and not self._aggregator(url) and url not in found:
                found.append(url)
        return found

    async def _refused(self, url: str) -> Message | None:
        """Why a page, or a hop on the way to it, is not read: only public https pages off aggregators are."""
        if urlsplit(url).scheme != "https":
            return Message.of("verify.page_not_https", "Page {url} not read: not an https page.", url=url)
        if self._aggregator(url):
            return Message.of(
                "verify.page_aggregator", "Page {url} not read: an aggregator's page never counts.", url=url
            )
        found = await asyncio.get_running_loop().getaddrinfo(host(url), 443, type=socket.SOCK_STREAM)
        addresses = [str(info[4][0]) for info in found]
        if any(_private(address) for address in addresses):
            return Message.of(
                "verify.page_private",
                "Page {url} not read: {host} is not a public address.",
                url=url,
                host=host(url),
            )
        self.pins[host(url)] = addresses[0]
        return None

    async def _fetch(self, url: str, steps: list[Message]) -> Page | None:
        """The page at `url`, following at most MAX_HOPS redirects and checking every hop."""
        moved = False
        for _ in range(MAX_HOPS + 1):
            if refused := await self._refused(url):
                steps.append(refused)
                return None
            budget = Budget(self.store.conn, f"page:{host(url)}", PAGE_CHECKS_PER_MINUTE)
            client = RecordingClient(self.pages, budget, "verify", CHECK_SECONDS, 2 * CHECK_SECONDS)
            try:
                response = await client.open(url)
            except RateLimited:
                busy = "Page {url} not checked: {site} was checked often just now."
                steps.append(Message.of("verify.page_busy", busy, url=url, site=host(url)))
                return None
            try:
                if response.next_request is not None:
                    url, moved = str(response.next_request.url), True
                    continue
                if response.status_code != HTTPStatus.OK:
                    return Page(url, response.status_code, "", moved)
                text = await self._text(url, response, steps)
                return Page(url, response.status_code, text, moved) if text is not None else None
            finally:
                await response.aclose()
        steps.append(
            Message.of(
                "verify.page_hops", "Page {url} not read: over {hops} redirects.", url=url, hops=MAX_HOPS
            )
        )
        return None

    @staticmethod
    async def _text(url: str, response: httpx.Response, steps: list[Message]) -> str | None:
        encoding = response.headers.get("content-encoding", "identity").lower()
        if encoding != "identity" and encoding not in _WBITS:
            unknown = "Page {url} not read: compressed in a format wwft can't read."
            steps.append(Message.of("verify.page_encoding", unknown, url=url))
            return None
        if (body := await _body(response, encoding)) is None:
            large = "Page {url} not read: over {megabytes} MB."
            steps.append(Message.of("verify.page_large", large, url=url, megabytes=PAGE_BYTES // 1_000_000))
            return None
        return _decode(response, body)

    async def _page(self, job: dict[str, Any], steps: list[Message]) -> tuple[Category, Message] | None:
        urls = self._page_urls(job)
        for name in dict.fromkeys(
            known[0].name for url in urls if (known := ats_of(url)) and not known[0].ats
        ):
            steps.append(Message.of("verify.ats_no_api", "ATS: {ats}, no public API.", ats=name))
        if not urls:
            steps.append(Message.of("verify.no_page", "No ATS board or employer page links to it."))
            return None
        try:
            async with asyncio.timeout(2 * CHECK_SECONDS):
                page = await self._fetch(urls[0], steps)
        except UNREAD as exc:
            steps.append(
                Message.of(
                    "verify.page_failed",
                    "Page {url} couldn't be read ({error}).",
                    url=urls[0],
                    error=type(exc).__name__,
                )
            )
            return None
        return self._read(job, urls[0], page, steps) if page else None

    def _read(
        self, job: dict[str, Any], requested: str, page: Page, steps: list[Message]
    ) -> tuple[Category, Message] | None:
        method = Message.of("verify.method_page", "page check")
        url, status = page.url, page.status
        if host(url) != host(requested) and not self._own(url, job["employer"].name):
            steps.append(
                Message.of("verify.page_elsewhere", "Page {url} is not the employer's own page.", url=url)
            )
            return None
        if status in (HTTPStatus.NOT_FOUND, HTTPStatus.GONE):
            steps.append(Message.of("verify.page_gone", "Page {url}: HTTP {status}.", url=url, status=status))
            return "closed", method
        if status != HTTPStatus.OK or _LOGIN.search(urlsplit(url).path):
            steps.append(
                Message.of(
                    "verify.page_unreadable",
                    "Page {url} couldn't be read (HTTP {status}).",
                    url=url,
                    status=status,
                )
            )
            return None
        text = normalize(html_to_text(page.markup))
        if closed := self.closed.search(text):
            steps.append(
                Message.of("verify.page_closed", "Page {url} says the job is closed", closed[0], url=url)
            )
            return "closed", method
        if not set(re.findall(r"\w{3,}", normalize(job["title"]))) <= set(re.findall(r"\w+", text)):
            return self._no_job(requested, page, steps)
        controls = "\n".join(normalize(html_to_text(found[2])) for found in _CONTROLS.finditer(page.markup))
        if self.apply.search(controls):
            steps.append(
                Message.of("verify.page_open", "Page {url} shows the job and a way to apply.", url=url)
            )
            return "verified_page", method
        steps.append(
            Message.of("verify.page_no_apply", "Page {url} shows the job but no way to apply.", url=url)
        )
        return "likely_open", method

    @staticmethod
    def _no_job(requested: str, page: Page, steps: list[Message]) -> tuple[Category, Message] | None:
        """A page without the job: closed when the employer's own site redirected there."""
        if page.moved and site_name(page.url) == site_name(requested):
            steps.append(
                Message.of(
                    "verify.page_redirect",
                    "Page {requested} sends you to {url}, a page without the job.",
                    requested=requested,
                    url=page.url,
                )
            )
            return "closed", Message.of("verify.method_page", "page check")
        steps.append(
            Message.of(
                "verify.page_no_job",
                "Page {url}: HTTP 200, but the job isn't in its text (it may load with JavaScript).",
                url=page.url,
            )
        )
        return None

    def _dates(self, job: dict[str, Any], steps: list[Message]) -> tuple[Category, Message]:
        method = Message.of("verify.method_dates", "the sources' dates")
        first = jobs.age_day(job)
        oldest = self.today - timedelta(days=current(self.store.conn, "verify.max_age_days"))
        if date.fromisoformat(first) < oldest:
            steps.append(Message.of("verify.old", "Its earliest date, {date}, is long past.", date=first))
            return "probably_closed", method
        return "unverifiable", method


def _recruiter_copies(shown: list[Candidate]) -> list[Candidate]:
    """A recruiter-of-record service posts one copy per country, each open only to its residents; the
    copies still shown are open to you, and are listed as one job (04, Recruiter-of-record copies). Copies
    whose client isn't named stay apart."""
    first: dict[tuple[str, str, str], Candidate] = {}
    kept = []
    for c in shown:
        employer: Employer = c.job["employer"]
        key = (
            (normalize(employer.agency), normalize(employer.name), normalize(c.job["title"]))
            if employer.agency and employer.name and c.job["remote"] == "remote"
            else None
        )
        if key in first:
            first[key].job["listings"] += c.job["listings"]
            continue
        if key:
            first[key] = c
        kept.append(c)
    return kept


def _verdict(found: Verification | None, minimum: ShownVerification) -> Message | None:
    """Closed and probably closed jobs are set aside, and checked ones below min_verification; a job not
    checked is shown as such."""
    if found is None:
        return None
    if found.category == "closed":
        return Message.of("job.closed", "closed")
    if found.category == "probably_closed":
        return Message.of("job.probably_closed", "probably closed")
    if ORDER.index(found.category) > ORDER.index(minimum):
        return Message.of("job.below_min_verification", "below your minimum verification")
    return None


async def verify_stage(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    """Verify the top results (verify.top_n, in score order); others keep a recent check or stay unchecked."""
    conn = ctx.store.conn
    earlier = [c for c in candidates if c.set_aside]
    shown = _recruiter_copies([c for c in candidates if not c.set_aside])
    found = stored(conn, {c.job["id"] for c in shown})
    due = [c for c in shown[: current(conn, "verify.top_n")] if c.job["id"] not in found]
    if due:
        packs = active_packs(conn)
        words = union_words(CORE_PAGE_WORDS, *(pack.page_words for pack in packs))
        resolver = Resolver.load(conn, packs, ctx.sources)
        pins: dict[str, str] = {}
        async with (
            open_http(CHECK_SECONDS) as http,
            open_http(CHECK_SECONDS, _pinned_transport(pins)) as pages,
        ):
            closed, apply = _words(words.closed), _words(words.apply)
            checker = Checker(ctx.store, http, pages, pins, resolver, closed, apply, ctx.judge.today)
            async with asyncio.TaskGroup() as group:
                running = {c.job["id"]: group.create_task(checker.check(c.job)) for c in due}
        for job_id, task in running.items():
            found[job_id] = task.result()
            if not TRANSIENT & {step.code for step in found[job_id].steps}:
                save(conn, job_id, found[job_id])
    minimum = ctx.filters.min_verification or current(conn, "min_verification")
    for c in shown:
        c.job["verification"] = found.get(c.job["id"])
        if verdict := _verdict(c.job["verification"], minimum):
            c.set_aside.append(verdict)
    if ctx.filters.sort == "date":
        shown.sort(key=lambda c: jobs.age_day(c.job), reverse=True)
    return sorted(shown, key=_group) + earlier


def _group(candidate: Candidate) -> int:
    """Results are grouped by category, strongest first, then those not checked; sort order within."""
    found: Verification | None = candidate.job["verification"]
    return ORDER.index(found.category) if found else len(ORDER)
