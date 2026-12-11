"""L2: what the user applied to and what happened next, and the already-applied match against new listings."""

import json
import re
import sqlite3
from datetime import date
from typing import Any, Literal, get_args

from pydantic import BaseModel

from wwft import jobs
from wwft.claims import normalize
from wwft.companies import legal_forms, normalize_company
from wwft.db import inserted_id
from wwft.messages import Message, t
from wwft.pipeline import Candidate
from wwft.settings import (
    APPLICATION_FIELD,
    LATER_CHANGE,
    Change,
    SettingError,
    Store,
    active_packs,
    later_changes,
    log_change,
)
from wwft.skills import find_skills, taxonomy
from wwft.sources import discover_sources

Status = Literal["applied", "screening", "interviewing", "offer", "rejected", "withdrawn", "no_response"]
STATUSES: tuple[str, ...] = get_args(Status)
Channel = Literal["ats_link", "email", "recruiter", "referral"]
TITLE_MATCH = 0.6  # share of title words two titles must have in common to be the same job
SINGLE_LETTERS = re.compile(r"\b[^\W\d_]\b")  # the m, f, d of "(m/f/d)"
# Seniority does not make two titles different jobs; a stack word (skills.json) does.
SENIORITY = frozenset(
    {"senior", "sr", "junior", "jr", "lead", "principal", "staff", "head", "mid", "medior", "trainee"}
)


class TrackApplication(BaseModel):
    """Create or update one application: name it by job_id, or by company and title."""

    job_id: int | None = None
    company: str | None = None
    title: str | None = None
    status: Status | None = None
    applied_at: date | None = None
    channel: Channel | None = None
    contact: str | None = None
    resume_label: str | None = None
    notes: str | None = None
    next_action_at: date | None = None
    note: str | None = None  # about this status change, kept in its history


def _title_words(title: str) -> frozenset[str]:
    words = SINGLE_LETTERS.sub(" ", re.sub(r"[^\w\s]", " ", normalize(title))).split()
    return frozenset(words) - SENIORITY


def _stack(title: str) -> frozenset[str]:
    return frozenset(skill for skill in find_skills(title) if taxonomy()[skill].stack)


def employer_forms(conn: sqlite3.Connection) -> frozenset[str]:
    return legal_forms(active_packs(conn))


def load_applications(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM applications ORDER BY applied_at DESC, id DESC").fetchall()
    return [dict(row) for row in rows]


def _day(applied_at: str | None) -> str:
    if applied_at is None:
        return t("applied.unknown_date", "an unknown date")
    day = date.fromisoformat(applied_at)
    return f"{day.day} {day:%b}"


class History:
    """Applications indexed by employer, so each job is compared with its own employer's only."""

    def __init__(self, applications: list[dict[str, Any]], forms: frozenset[str]) -> None:
        self.forms = forms
        self._titles: dict[str, tuple[frozenset[str], frozenset[str]]] = {}  # per search: words, stack
        self.by_job = {app["job_id"]: app for app in reversed(applications) if app["job_id"] is not None}
        self.by_employer: dict[str, list[dict[str, Any]]] = {}
        for app in applications:
            # TODO(lane E): key on the resolved employer when a job has one; until then, the posted name.
            self.by_employer.setdefault(normalize_company(app["company"] or "", forms), []).append(app)

    def _read(self, title: str) -> tuple[frozenset[str], frozenset[str]]:
        if title not in self._titles:
            self._titles[title] = (_title_words(title), _stack(title))
        return self._titles[title]

    def similar_titles(self, first: str, second: str) -> bool:
        (words, stack), (other, other_stack) = self._read(first), self._read(second)
        return (
            stack == other_stack
            and bool(words | other)
            and len(words & other) / len(words | other) >= TITLE_MATCH
        )

    def _similar(self, job: dict[str, Any], apps: list[dict[str, Any]]) -> dict[str, Any] | None:
        return next((app for app in apps if self.similar_titles(job["title"], app["title"])), None)

    def message(self, job: dict[str, Any]) -> tuple[Message, bool] | None:
        """Why a job matches your history, and whether that sets it aside.

        The same job or employer (and a close title) sets it aside; a title alone, because the job or the
        application has no company, is only a possible duplicate.
        """
        company = normalize_company(job["company"] or "", self.forms)
        found = self.by_job.get(job["id"])
        if found is None and company:
            found = self._similar(job, self.by_employer.get(company, []))
        if found:
            return self._already(found), True
        every = [app for group in self.by_employer.values() for app in group]
        title_only = self._similar(job, every if not company else self.by_employer.get("", []))
        return (self._possible(title_only), False) if title_only else None

    @staticmethod
    def _already(app: dict[str, Any]) -> Message:
        via = app["via"] or t("applied.via_history", "your history")
        detail = f"{_day(app['applied_at'])} via {via}"
        if app["current_status"] == "rejected":
            return Message.of("job.already_rejected", "already applied and rejected", detail)
        return Message.of("job.already_applied", "already applied", detail)

    @staticmethod
    def _possible(app: dict[str, Any]) -> Message:
        message = 'Possible duplicate: on {date} you applied to "{title}" (no company recorded)'
        return Message.of("job.duplicate", message, date=_day(app["applied_at"]), title=app["title"])


def set_aside_duplicates(candidates: list[Candidate], history: History) -> None:
    """Of listings with the same employer, city and nearly the same title, the first stays."""
    kept: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for candidate in candidates:
        job = candidate.job
        if candidate.set_aside or not job["company"]:
            continue
        group = kept.setdefault(
            (normalize_company(job["company"], history.forms), jobs.city(job["location"])), []
        )
        twin = next((other for other in group if history.similar_titles(other["title"], job["title"])), None)
        if twin:
            candidate.set_aside = Message.of(
                "job.duplicate", "duplicate", f"job {twin['id']}: {twin['title']}"
            )
        else:
            group.append(job)


def require_job(conn: sqlite3.Connection, job_id: int) -> dict[str, Any]:
    found = jobs.load_jobs(conn, {job_id})
    if not found:
        raise SettingError(t("track.no_job", "no job with id {job_id}", job_id=job_id))
    return found[0]


def _source_name(job: dict[str, Any]) -> str:
    source = job["listings"][0]["source"]
    found = discover_sources().get(source)
    return found.adapter.info.name if found else source


def _event(conn: sqlite3.Connection, application_id: int, **fields: str | None) -> None:
    """One history row: status, and optionally note, date (default today) and source (default user)."""
    row = {"date": date.today().isoformat(), "note": None, "source": "user"}
    row |= {key: value for key, value in fields.items() if value is not None}
    conn.execute(
        "INSERT INTO application_events (application_id, status, date, note, source) VALUES (?, ?, ?, ?, ?)",
        (application_id, row["status"], row["date"], row["note"], row["source"]),
    )


def application_key(company: str | None, title: str, forms: frozenset[str]) -> tuple[str, str]:
    return normalize(title), normalize_company(company or "", forms)


def find_application(
    conn: sqlite3.Connection, job_id: int | None, company: str | None, title: str, forms: frozenset[str]
) -> int | None:
    """The application for this job, or else the one with the same employer and title."""
    if job_id is not None:
        row = conn.execute("SELECT id FROM applications WHERE job_id = ?", (job_id,)).fetchone()
        if row:
            return int(row["id"])
    key = application_key(company, title, forms)
    return next(
        (
            app["id"]
            for app in load_applications(conn)
            if application_key(app["company"], app["title"], forms) == key
        ),
        None,
    )


def get_application(conn: sqlite3.Connection, application_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM applications WHERE id = ?", (application_id,)).fetchone()
    events = conn.execute(
        "SELECT status, date, note, source FROM application_events WHERE application_id = ? ORDER BY id",
        (application_id,),
    )
    return dict(row) | {"history": [dict(event) for event in events]}


def create_application(conn: sqlite3.Connection, row: dict[str, Any], note: str | None) -> int:
    marks = ", ".join("?" * len(row))
    cursor = conn.execute(f"INSERT INTO applications ({', '.join(row)}) VALUES ({marks})", list(row.values()))
    application_id = inserted_id(cursor)
    _event(conn, application_id, status=row["current_status"], note=note, date=row.get("applied_at"))
    return application_id


def _update(
    conn: sqlite3.Connection, application_id: int, given: dict[str, Any], update: TrackApplication
) -> int | None:
    """Apply the changes; the id of the logged status change (what undo_change takes), if there was one."""
    row = conn.execute("SELECT current_status FROM applications WHERE id = ?", (application_id,)).fetchone()
    status = update.status or row["current_status"]
    changed = status != row["current_status"]
    change_id = None
    if changed:
        given["current_status"] = status
        names = (json.dumps(row["current_status"]), json.dumps(status))
        change_id = log_change(conn, f"{APPLICATION_FIELD}{application_id}", *names, "user")
    if changed or update.note:
        _event(conn, application_id, status=status, note=update.note)
    if given:
        assignments = ", ".join(f"{name} = ?" for name in given)
        conn.execute(f"UPDATE applications SET {assignments} WHERE id = ?", (*given.values(), application_id))
    return change_id


def undo_status(store: Store, row: sqlite3.Row) -> Change:
    """Undo a logged status change by appending the event that restores the old status; nothing is deleted."""
    application_id = int(row["field"].removeprefix(APPLICATION_FIELD))
    old = json.loads(row["old_value"])
    conn = store.conn
    if later := later_changes(conn, (row["field"],), row["id"]):
        raise SettingError(
            t("undo.later_change", LATER_CHANGE, field=row["field"], change_id=row["id"], later=later)
        )
    with conn:
        _event(conn, application_id, status=old, note=f"undo of change {row['id']}", source="undo")
        conn.execute("UPDATE applications SET current_status = ? WHERE id = ?", (old, application_id))
        new_id = log_change(conn, row["field"], row["new_value"], row["old_value"], "undo")
        conn.execute("UPDATE preference_changes SET undone = 1 WHERE id IN (?, ?)", (row["id"], new_id))
    return Change(row["field"], old, new_id, {})


def track(store: Store, update: TrackApplication) -> dict[str, Any]:
    """Create the application, or update it and add its status change to the history."""
    conn = store.conn
    company, title, via = update.company, update.title, None
    if update.job_id is not None:
        job = require_job(conn, update.job_id)
        company, title, via = job["company"], job["title"], _source_name(job)
    if not title:
        raise SettingError(t("track.need_job", "give a job_id, or the title and company of the job"))
    given = {
        name: value.isoformat() if isinstance(value, date) else value
        for name in ("applied_at", "channel", "contact", "resume_label", "notes", "next_action_at")
        if (value := getattr(update, name)) is not None
    }
    with conn:
        found = find_application(conn, update.job_id, company, title, employer_forms(conn))
        change_id = None
        if found is None:
            row = {"applied_at": date.today().isoformat(), **given}
            row |= {"job_id": update.job_id, "company": company, "title": title, "via": via}
            found = create_application(
                conn, row | {"current_status": update.status or "applied"}, update.note
            )
        else:
            given |= {"job_id": update.job_id} if update.job_id is not None else {}
            change_id = _update(conn, found, given, update)
    return get_application(conn, found) | ({"change_id": change_id} if change_id else {})


def list_applications(
    conn: sqlite3.Connection, status: Status | None, since: date | None, company: str | None
) -> list[dict[str, Any]]:
    wanted = [
        app
        for app in load_applications(conn)
        if (status is None or app["current_status"] == status)
        and (since is None or (app["applied_at"] or "") >= since.isoformat())
        and (company is None or normalize(company) in normalize(app["company"] or ""))
    ]
    return [get_application(conn, app["id"]) for app in wanted]
