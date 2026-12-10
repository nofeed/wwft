"""L2: what the user applied to and what happened next, and the already-applied match against new listings."""

import re
import sqlite3
from datetime import date
from typing import Any, Literal, get_args

from pydantic import BaseModel

from wwft import jobs
from wwft.claims import normalize
from wwft.companies import normalize_company
from wwft.db import inserted_id
from wwft.messages import Message, t
from wwft.pipeline import Candidate
from wwft.settings import SettingError, Store
from wwft.sources import discover_sources

Status = Literal["applied", "screening", "interviewing", "offer", "rejected", "withdrawn", "no_response"]
STATUSES: tuple[str, ...] = get_args(Status)
Channel = Literal["ats_link", "email", "recruiter", "referral"]
TITLE_MATCH = 0.6  # share of title words two titles must have in common to be the same job
SINGLE_LETTERS = re.compile(r"\b[^\W\d_]\b")  # the m, f, d of "(m/f/d)"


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


def _title_words(title: str) -> set[str]:
    return set(SINGLE_LETTERS.sub(" ", re.sub(r"[^\w\s]", " ", normalize(title))).split())


def same_job(first: tuple[str | None, str], second: tuple[str | None, str], forms: frozenset[str]) -> bool:
    """Same employer, or one of them unknown, and titles with most words in common."""
    (company, title), (other_company, other_title) = first, second
    if (
        company
        and other_company
        and normalize_company(company, forms) != normalize_company(other_company, forms)
    ):
        return False
    words, other = _title_words(title), _title_words(other_title)
    return bool(words | other) and len(words & other) / len(words | other) >= TITLE_MATCH


def load_applications(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM applications ORDER BY applied_at DESC, id DESC").fetchall()
    return [dict(row) for row in rows]


def _day(applied_at: str | None) -> str:
    if applied_at is None:
        return t("applied.unknown_date", "an unknown date")
    day = date.fromisoformat(applied_at)
    return f"{day.day} {day:%b}"


def history_message(
    job: dict[str, Any], history: list[dict[str, Any]], forms: frozenset[str], names: dict[str, str]
) -> Message | None:
    """Why a job is set aside because you applied to it (or it, or its repost, turned you down)."""
    found = next(
        (
            app
            for app in history
            if app["job_id"] == job["id"]
            or same_job((job["company"], job["title"]), (app["company"], app["title"]), forms)
        ),
        None,
    )
    if found is None:
        return None
    via = names.get(found["via"] or "", found["via"]) or t("applied.via_history", "your history")
    when = {"date": _day(found["applied_at"]), "via": via}
    if found["current_status"] == "rejected":
        return Message.of("job.already_rejected", "already applied on {date} via {via} and rejected", **when)
    return Message.of("job.already_applied", "already applied on {date} via {via}", **when)


def set_aside_duplicates(candidates: list[Candidate], forms: frozenset[str]) -> None:
    """Of listings with the same employer, city and nearly the same title, the first stays."""
    kept: list[dict[str, Any]] = []
    for candidate in candidates:
        job = candidate.job
        if candidate.set_aside or not job["company"]:
            continue
        twin = next(
            (
                other
                for other in kept
                if jobs.city(other["location"]) == jobs.city(job["location"])
                and same_job((other["company"], other["title"]), (job["company"], job["title"]), forms)
            ),
            None,
        )
        if twin:
            message = "duplicate of job {id}: {title}"
            candidate.set_aside = Message.of("job.duplicate", message, id=twin["id"], title=twin["title"])
        else:
            kept.append(job)


def require_job(conn: sqlite3.Connection, job_id: int) -> dict[str, Any]:
    found = jobs.load_jobs(conn, {job_id})
    if not found:
        raise SettingError(t("track.no_job", "no job with id {job_id}", job_id=job_id))
    return found[0]


def _source_name(job: dict[str, Any]) -> str:
    source = job["listings"][0]["source"]
    found = discover_sources().get(source)
    return found.adapter.info.name if found else source


def _event(conn: sqlite3.Connection, application_id: int, status: str, note: str | None) -> None:
    conn.execute(
        "INSERT INTO application_events (application_id, status, date, note, source) "
        "VALUES (?, ?, ?, ?, 'user')",
        (application_id, status, date.today().isoformat(), note),
    )


def find_application(
    conn: sqlite3.Connection, job_id: int | None, company: str | None, title: str
) -> int | None:
    if job_id is not None:
        row = conn.execute("SELECT id FROM applications WHERE job_id = ?", (job_id,)).fetchone()
        return row["id"] if row else None
    same = (normalize(title), normalize(company or ""))
    found = (
        app
        for app in load_applications(conn)
        if (normalize(app["title"]), normalize(app["company"] or "")) == same
    )
    return next((app["id"] for app in found), None)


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
    _event(conn, application_id, row["current_status"], note)
    return application_id


def _update(
    conn: sqlite3.Connection, application_id: int, given: dict[str, Any], update: TrackApplication
) -> None:
    row = conn.execute("SELECT current_status FROM applications WHERE id = ?", (application_id,)).fetchone()
    if update.status and update.status != row["current_status"]:
        given["current_status"] = update.status
        _event(conn, application_id, update.status, update.note)
    if given:
        assignments = ", ".join(f"{name} = ?" for name in given)
        conn.execute(f"UPDATE applications SET {assignments} WHERE id = ?", (*given.values(), application_id))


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
        found = find_application(conn, update.job_id, company, title)
        if found is None:
            row = {"applied_at": date.today().isoformat(), **given}
            row |= {"job_id": update.job_id, "company": company, "title": title, "via": via}
            found = create_application(
                conn, row | {"current_status": update.status or "applied"}, update.note
            )
        else:
            _update(conn, found, given, update)
    return get_application(conn, found)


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
