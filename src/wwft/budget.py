"""The fetch log: every HTTP request and fetch attempt per source, and the rate budget it leaves.

The log is in the database, so a budget holds across processes and concurrent searches.
"""

import asyncio
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any

import httpx

from wwft import __version__
from wwft.db import inserted_id, now
from wwft.sources import MAX_BACKOFF_SECONDS, RateLimited, SourceInfo, retry_until

BLOCKED = "blocked:"


def _window(per_minute: float) -> tuple[timedelta, int]:
    """The span a limit is counted over, and the requests allowed in it (4 a day: one per 6 hours)."""
    if per_minute >= 1:
        return timedelta(minutes=1), int(per_minute)
    return timedelta(minutes=1 / per_minute), 1


@dataclass(frozen=True)
class Budget:
    conn: sqlite3.Connection
    source: str
    per_minute: float

    def _recent(self) -> list[datetime]:
        span, _ = _window(self.per_minute)
        since = (datetime.now(UTC) - span).isoformat(timespec="microseconds")
        rows = self.conn.execute(
            "SELECT at FROM source_fetches WHERE source = ? AND kind = 'request' AND at >= ? "
            "AND (status = 'sent' OR status GLOB '[0-9]*') ORDER BY at",  # no response: not counted
            (self.source, since),
        )
        return [datetime.fromisoformat(row["at"]) for row in rows]

    def _blocked_until(self) -> datetime | None:
        """The end of the longest back-off a 429 logged (request rows with status blocked:<time>), if running.

        A time that doesn't parse or has no zone is ignored; one past the cap counts as the cap."""
        now_ = datetime.now(UTC)
        since = (now_ - timedelta(seconds=MAX_BACKOFF_SECONDS)).isoformat(timespec="microseconds")
        rows = self.conn.execute(
            "SELECT status FROM source_fetches WHERE source = ? AND kind = 'request' AND at >= ? "
            "AND status LIKE 'blocked:%'",
            (self.source, since),
        )
        ends = []
        for row in rows:
            try:
                until = datetime.fromisoformat(row["status"].removeprefix(BLOCKED))
            except ValueError:
                continue
            if until.tzinfo:
                ends.append(min(until, now_ + timedelta(seconds=MAX_BACKOFF_SECONDS)))
        return max((end for end in ends if end > now_), default=None)

    def left(self) -> int:
        _, allowed = _window(self.per_minute)
        return 0 if self._blocked_until() else max(allowed - len(self._recent()), 0)

    def next_slot(self) -> datetime:
        """When the next request is allowed: now if the budget has room."""
        if blocked := self._blocked_until():
            return blocked
        recent = self._recent()
        span, allowed = _window(self.per_minute)
        if len(recent) < allowed:
            return datetime.now(UTC)
        return recent[len(recent) - allowed] + span


def source_budget(conn: sqlite3.Connection, info: SourceInfo, rate_limits: dict[str, float]) -> Budget:
    """A source's budget: your rate limit for it (sources.rate_limits), or its own."""
    return Budget(conn, info.id, rate_limits.get(info.id, info.rate_limit_per_minute))


def _log(conn: sqlite3.Connection, *row: str) -> int:
    """One row of the log: source, scope, kind, status, time."""
    cursor = conn.execute(
        "INSERT INTO source_fetches (source, scope, kind, status, at) VALUES (?, ?, ?, ?, ?)", row
    )
    return inserted_id(cursor)


def record_fetch(conn: sqlite3.Connection, source: str, scope: str, status: str, at: str) -> None:
    with conn:
        _log(conn, source, scope, "fetch", status, at)


def last_fetch(
    conn: sqlite3.Connection, source: str, scope: str, statuses: tuple[str, ...] = ("ok",)
) -> str | None:
    """When the latest fetch that ended so started; a partial one doesn't make the cache fresh."""
    marks = ",".join("?" * len(statuses))
    row = conn.execute(
        "SELECT max(at) AS at FROM source_fetches WHERE source = ? AND scope = ? AND kind = 'fetch' "  # noqa: S608 - only ? marks are added
        f"AND status IN ({marks})",
        (source, scope, *statuses),
    ).fetchone()
    return row["at"] if row else None


def latest_fetch(conn: sqlite3.Connection, source: str, scope: str) -> dict[str, str] | None:
    """The latest fetch attempt, complete or not: when it started and how it ended."""
    row = conn.execute(
        "SELECT at, status FROM source_fetches WHERE source = ? AND scope = ? AND kind = 'fetch' "
        "ORDER BY at DESC LIMIT 1",
        (source, scope),
    ).fetchone()
    return {"at": row["at"], "status": row["status"]} if row else None


def open_http(timeout: float, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """The HTTP client every request of a search goes through, wrapped per source by RecordingClient."""
    headers = {"User-Agent": f"wwft/{__version__}"}
    return httpx.AsyncClient(timeout=timeout, headers=headers, follow_redirects=True, transport=transport)


def page_request(http: httpx.AsyncClient, url: str) -> httpx.Request:
    return http.build_request("GET", url, headers={"Accept-Encoding": "gzip, deflate"})


class RecordingClient:
    """An adapter's HTTP client: refuses a request over budget and logs every one it sends.

    A request that gets no response (its status is the error's name) doesn't count against the budget.
    Past `total_seconds` it reports no budget left, so a paging adapter returns the pages it has.
    """

    def __init__(
        self,
        http: httpx.AsyncClient,
        budget: Budget,
        scope: str,
        request_seconds: float,
        total_seconds: float,
    ) -> None:
        self._http = http
        self._budget = budget
        self._scope = scope
        self._request_seconds = request_seconds
        self._deadline = time.monotonic() + total_seconds
        self.stopped_short = False

    def budget_left(self) -> int:
        left = 0 if time.monotonic() >= self._deadline else self._budget.left()
        self.stopped_short = self.stopped_short or left == 0
        return left

    def _claim(self) -> int:
        """Take one request from the budget: checked and logged under a write lock, so two processes
        can't both take the last one."""
        conn = self._budget.conn
        conn.execute("BEGIN IMMEDIATE")
        with conn:
            if self._budget.left() == 0:
                raise RateLimited(self._budget.next_slot().isoformat(timespec="seconds"))
            return _log(conn, self._budget.source, self._scope, "request", "sent", now())

    def _set_status(self, request_id: int, status: str) -> None:
        with self._budget.conn:
            self._budget.conn.execute(
                "UPDATE source_fetches SET status = ? WHERE id = ?", (status, request_id)
            )

    def _block(self, response: httpx.Response) -> None:
        """Log the back-off a 429 asks for; Budget refuses requests until it ends."""
        until = BLOCKED + retry_until(response).isoformat()
        with self._budget.conn:
            _log(self._budget.conn, self._budget.source, self._scope, "request", until, now())

    async def get(self, url: str, params: Mapping[str, Any] | None = None) -> httpx.Response:
        return await self._send(self._http.build_request("GET", url, params=params))

    async def post(self, url: str, json: Mapping[str, Any]) -> httpx.Response:
        return await self._send(self._http.build_request("POST", url, json=json))

    async def open(self, url: str) -> httpx.Response:
        """One request, redirects not followed and the body not read or decoded: the caller reads and
        closes it."""
        return await self._send(page_request(self._http, url), stream=True, follow_redirects=False)

    async def _send(self, request: httpx.Request, **options: Any) -> httpx.Response:
        url = str(request.url)
        request_id = self._claim()
        try:
            async with asyncio.timeout(self._request_seconds):
                response = await self._http.send(request, **options)
        except (httpx.HTTPError, TimeoutError) as exc:
            self._set_status(request_id, type(exc).__name__)
            if isinstance(exc, httpx.TimeoutException | TimeoutError):
                self.stopped_short = True
                raise TimeoutError(url) from exc
            raise
        self._set_status(request_id, str(response.status_code))
        if response.status_code == HTTPStatus.TOO_MANY_REQUESTS:
            self.stopped_short = True
            self._block(response)
        return response
