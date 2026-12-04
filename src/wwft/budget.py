"""The fetch log: every HTTP request and fetch attempt per source, and the rate budget it leaves.

The log is in the database, so a budget holds across processes and concurrent searches.
"""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from wwft.db import inserted_id, now
from wwft.sources import RateLimited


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
            "SELECT at FROM source_fetches WHERE source = ? AND kind = 'request' AND at >= ? ORDER BY at",
            (self.source, since),
        )
        return [datetime.fromisoformat(row["at"]) for row in rows]

    def left(self) -> int:
        _, allowed = _window(self.per_minute)
        return max(allowed - len(self._recent()), 0)

    def next_slot(self) -> datetime:
        """When the next request is allowed: now if the budget has room."""
        recent = self._recent()
        span, allowed = _window(self.per_minute)
        if len(recent) < allowed:
            return datetime.now(UTC)
        return recent[len(recent) - allowed] + span


def record_fetch(conn: sqlite3.Connection, source: str, scope: str, status: str, at: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO source_fetches (source, scope, kind, status, at) VALUES (?, ?, 'fetch', ?, ?)",
            (source, scope, status, at),
        )


def last_fetch(conn: sqlite3.Connection, source: str, scope: str) -> str | None:
    """When the latest fetch that saved listings started."""
    row = conn.execute(
        "SELECT max(at) AS at FROM source_fetches WHERE source = ? AND scope = ? AND kind = 'fetch' "
        "AND status IN ('ok', 'partial')",
        (source, scope),
    ).fetchone()
    return row["at"] if row else None


class RecordingClient:
    """An adapter's HTTP client: refuses a request over budget and logs every one it sends."""

    def __init__(self, http: httpx.AsyncClient, budget: Budget, scope: str) -> None:
        self._http = http
        self._budget = budget
        self._scope = scope
        self.stopped_short = False

    def budget_left(self) -> int:
        left = self._budget.left()
        self.stopped_short = self.stopped_short or left == 0
        return left

    def _log(self, status: str) -> int:
        with self._budget.conn:
            cursor = self._budget.conn.execute(
                "INSERT INTO source_fetches (source, scope, kind, status, at) VALUES (?, ?, 'request', ?, ?)",
                (self._budget.source, self._scope, status, now()),
            )
        return inserted_id(cursor)

    def _set_status(self, request_id: int, status: str) -> None:
        with self._budget.conn:
            self._budget.conn.execute(
                "UPDATE source_fetches SET status = ? WHERE id = ?", (status, request_id)
            )

    async def get(self, url: str, params: Mapping[str, Any] | None = None) -> httpx.Response:
        if self._budget.left() == 0:
            raise RateLimited(self._budget.next_slot().isoformat(timespec="seconds"))
        request_id = self._log("sent")
        try:
            response = await self._http.get(url, params=params)
        except httpx.HTTPError as exc:
            self._set_status(request_id, type(exc).__name__)
            raise
        self._set_status(request_id, str(response.status_code))
        return response
