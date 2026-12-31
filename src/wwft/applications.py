"""L2: what the user applied to and what happened next, and the already-applied match against new listings."""

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any, Literal, NamedTuple, get_args

from pydantic import BaseModel

from wwft import jobs
from wwft.claims import normalize
from wwft.companies import legal_forms, normalize_company
from wwft.db import inserted_id
from wwft.employers import Employer, require_job
from wwft.extraction import company_name
from wwft.extraction.employer import client_description, employer_and_agency, same_client
from wwft.messages import Message, t
from wwft.packs import NonEmpty, installed_packs
from wwft.packs.localities import Gazetteer, Locality
from wwft.pipeline import Candidate
from wwft.settings import SettingError, Store, active_packs, current
from wwft.skills import find_skills, taxonomy
from wwft.sources import installed_infos, source_name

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
    """Create or update one application: name it by job_id, or by company, title and location."""

    job_id: int | None = None
    company: str | None = None
    title: NonEmpty | None = None
    location: str | None = None  # part of the name; by job_id, the job's
    status: Status | None = None
    applied_at: date | None = None
    channel: Channel | None = None
    contact: str | None = None
    resume_label: str | None = None
    notes: str | None = None
    next_action_at: date | None = None
    note: str | None = None  # about this status change, kept in its history


def _title_words(title: str, gender: re.Pattern[str]) -> frozenset[str]:
    words = SINGLE_LETTERS.sub(" ", re.sub(r"[^\w\s]", " ", jobs.normalize_title(title, gender))).split()
    return frozenset(words) - SENIORITY


def _stack(title: str) -> frozenset[str]:
    return frozenset(skill for skill in find_skills(title) if taxonomy()[skill].stack)


class Matchers(NamedTuple):
    forms: frozenset[str]  # legal forms an employer's name drops
    places: Gazetteer


def matchers(conn: sqlite3.Connection) -> Matchers:
    return Matchers(legal_forms(active_packs(conn)), Gazetteer(installed_packs()))


def _key(found: Locality) -> str:
    return f"{normalize(found.name)} ({' '.join(found.provinces)})"  # Castro (BG) is not Castro (LE)


def _locality(location: str | None, places: Gazetteer) -> tuple[str, str]:
    """A location's city key and its name to show: the place the gazetteer finds, else the first part as
    written, not shown when it names no place."""
    if found := places.locate(location) if location else None:
        return _key(found), found.name
    part = jobs.city_name(location)
    return normalize(part), "" if places.names_no_place(part) else part


def city(location: str | None, places: Gazetteer) -> str:
    return _locality(location, places)[0]


def _comune(location: str | None, places: Gazetteer) -> str:
    """The key of the municipality a location names; empty for a region, a country or a work mode."""
    found = places.locate(location) if location else None
    return _key(found) if found and found.kind == "municipality" else ""


def common_titles(conn: sqlite3.Connection, gender: re.Pattern[str]) -> frozenset[frozenset[str]]:
    """Titles too common for a possible-duplicate note (T20): the packs' generic titles, and those of more
    than applications.generic_title_per_week jobs seen in the last 7 days."""
    since = (date.today() - timedelta(days=7)).isoformat()
    rows = conn.execute("SELECT title FROM jobs WHERE last_seen_at >= ?", (since,))
    seen = Counter(_title_words(row["title"], gender) for row in rows)
    limit = current(conn, "applications.generic_title_per_week")
    generic = {_title_words(title, gender) for pack in active_packs(conn) for title in pack.generic_titles}
    return frozenset(generic | {words for words, count in seen.items() if count > limit})


def load_applications(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Each with its job's description, location (job_location), country and hiring_region (None without a
    job), the day its current status was set (status_since) and of its last event (updated_at)."""
    rows = conn.execute(
        "WITH events AS (SELECT application_id, id, date, "
        "status IS NOT lag(status) OVER (PARTITION BY application_id ORDER BY id) AS starts "
        "FROM application_events), "
        "since AS (SELECT application_id, date AS status_since, max(id) FROM events WHERE starts "
        "GROUP BY application_id), "
        "updated AS (SELECT application_id, max(date) AS updated_at FROM events GROUP BY application_id) "
        "SELECT a.*, j.description, j.location AS job_location, j.country, j.hiring_region, "
        "s.status_since, u.updated_at FROM applications a "
        "LEFT JOIN jobs j ON j.id = a.job_id "
        "LEFT JOIN since s ON s.application_id = a.id LEFT JOIN updated u ON u.application_id = a.id "
        "ORDER BY a.applied_at DESC, a.id DESC"
    ).fetchall()
    return [dict(row) for row in rows]


class History:
    """Applications indexed by employer, so each job is compared with its own employer's only."""

    def __init__(
        self,
        applications: list[dict[str, Any]],
        matchers: Matchers,
        gender: re.Pattern[str],
        common: frozenset[frozenset[str]],
        reapply_after_days: int,
    ) -> None:
        self.forms, self.places = matchers
        self.gender = gender  # title gender forms (jobs.gender_forms)
        self.common = common  # common_titles
        self.rejected_since = (date.today() - timedelta(days=reapply_after_days)).isoformat()
        self._titles: dict[str, tuple[frozenset[str], frozenset[str]]] = {}  # per search: words, stack
        self.by_job = {app["job_id"]: app for app in reversed(applications) if app["job_id"] is not None}
        # A listing that moved to another job (its city changed) is still the job you applied to.
        self.by_listing = {
            tuple(key): app for app in reversed(applications) for key in json.loads(app["listings"] or "[]")
        }
        self.by_employer: dict[str, list[dict[str, Any]]] = {}
        for app in applications:
            key = normalize_company(company_name(app) or "", self.forms)
            self.by_employer.setdefault(key, []).append(app)
        # Agency posts you applied to whose client is unnamed, by the words that describe it.
        self.unnamed_clients = [
            (app, words) for app in applications if app["description"] and (words := _unnamed_client(app))
        ]

    def _read(self, title: str) -> tuple[frozenset[str], frozenset[str]]:
        if title not in self._titles:
            self._titles[title] = (_title_words(title, self.gender), _stack(title))
        return self._titles[title]

    def similar_titles(self, first: str, second: str) -> bool:
        (words, stack), (other, other_stack) = self._read(first), self._read(second)
        return (
            stack == other_stack
            and bool(words | other)
            and len(words & other) / len(words | other) >= TITLE_MATCH
        )

    def _same_role(self, job: dict[str, Any], company: str) -> list[dict[str, Any]]:
        return [
            app
            for app in self.by_employer.get(company, [])
            if self.similar_titles(job["title"], app["title"])
        ]

    def message(self, job: dict[str, Any]) -> tuple[Message, bool] | None:
        """Why a job matches your history, and whether that sets it aside.

        The same job (or one of its listings), or the same employer, a close title and the same municipality
        (a repost), sets it aside; a rejection does only for the same job, within
        applications.reapply_after_days (T17), else it is a flag. The same employer and title in another or an
        unknown municipality is only a flag. The employer is the resolved one or the posted company (C2). A
        close title of an application with no company, at the agency that posted a job whose client is
        unknown, or at any agency for a client described alike (T5), in the same municipality (T20), is a
        possible duplicate, unless either title is too common (common_titles).
        """
        employer: Employer = job["employer"]
        names = (employer.name, company_name(job)) if employer.name else ()
        companies = dict.fromkeys(
            key for name in names if name and (key := normalize_company(name, self.forms))
        )
        listed = (
            app
            for key in listing_keys(job)
            if (app := self.by_listing.get(key))
            # The ad you applied through; the others of a job may be for another country.
            and (list(key) == json.loads(app["listings"])[0] or not self._abroad(job, app))
        )
        if found := self.by_job.get(job["id"]) or next(listed, None):
            if found["current_status"] == "rejected" and found["status_since"] > self.rejected_since:
                return self._rejected(found), True
            return self._applied(found)
        same_role = [app for company in companies for app in self._same_role(job, company)]
        if found := next(self._in(same_role, job), None):
            return self._applied(found)
        if same_role:
            return self._elsewhere(same_role[0]), False
        agency = normalize_company(employer.agency or "", self.forms)
        if self._common(job["title"]):
            return None
        title_only = self._same_role(job, "" if companies else agency) if companies or agency else []
        if employer.agency and not companies:
            title_only += self._same_client(job, employer.agency)
        found = next((app for app in self._in(title_only, job) if not self._common(app["title"])), None)
        return (self._possible(found), False) if found else None

    def _common(self, title: str) -> bool:
        return self._read(title)[0] in self.common

    def _in(self, apps: list[dict[str, Any]], job: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """The applications in a job's municipality; none when it is unknown."""
        here = _comune(job["location"], self.places)
        return (
            app
            for app in apps
            if here and _comune(app["location"], self.places) == here and not self._abroad(job, app)
        )

    def _abroad(self, job: dict[str, Any], app: dict[str, Any]) -> bool:
        """Whether a job and the one applied to are for different countries."""
        here = jobs.job_country(job, self.places)
        there = jobs.settled_country(app | {"location": app["job_location"] or app["location"]}, self.places)
        return bool(here and there) and here != there

    def _same_client(self, job: dict[str, Any], agency: str) -> list[dict[str, Any]]:
        """Applications to a post by any agency for a client described alike, with a close title."""
        if not self.unnamed_clients:
            return []
        words = client_description(job["title"], job["description"], agency)
        return [
            app
            for app, theirs in self.unnamed_clients
            if self.similar_titles(job["title"], app["title"]) and same_client(words, theirs)
        ]

    @staticmethod
    def _via(app: dict[str, Any]) -> dict[str, str]:
        return {
            "date": jobs.short_day(app["applied_at"]),
            "via": app["via"] or t("applied.via_history", "your history"),
        }

    def _rejected(self, app: dict[str, Any]) -> Message:
        message = "already applied on {date} via {via}, then rejected"
        return Message.of("job.already_rejected", message, **self._via(app))

    def _applied(self, app: dict[str, Any]) -> tuple[Message, bool]:
        """Already applied sets the job aside; a rejection here is only a flag."""
        if app["current_status"] == "rejected":
            message = "You were rejected for this role on {date}"
            return Message.of("job.rejected_before", message, date=jobs.short_day(app["status_since"])), False
        message = "already applied on {date} via {via}"
        return Message.of("job.already_applied", message, **self._via(app)), True

    def _elsewhere(self, app: dict[str, Any]) -> Message:
        where = _locality(app["location"], self.places)[1]
        return Message.of(
            "job.applied_same_role_elsewhere",
            "You applied to the same role{where} on {date}",
            where=t("applied.in_city", " in {city}", city=where) if where else "",
            date=jobs.short_day(app["applied_at"]),
        )

    @staticmethod
    def _possible(app: dict[str, Any]) -> Message:
        """A close title: of an application with no company, or of one at the agency that posted the job."""
        values = {"date": jobs.short_day(app["applied_at"]), "title": app["title"]}
        if app["company"]:
            message = 'Possible duplicate: on {date} you applied to "{title}" at {agency}'
            return Message.of("job.possible_duplicate_agency", message, agency=app["company"], **values)
        message = 'Possible duplicate: on {date} you applied to "{title}" (no company recorded)'
        return Message.of("job.possible_duplicate", message, **values)


def set_aside_duplicates(candidates: list[Candidate], history: History) -> None:
    """Of listings with the same employer, city, country and nearly the same title, the first stays; one for
    no stated country duplicates one that is, when those alike are all for one country."""
    groups: dict[tuple[str, str], list[Candidate]] = {}
    for candidate in candidates:
        job = candidate.job
        if job["company"]:
            key = normalize_company(job["company"], history.forms), city(job["location"], history.places)
            groups.setdefault(key, []).append(candidate)
    for group in groups.values():
        _keep_first(group, history)


def _keep_first(group: list[Candidate], history: History) -> None:
    countries = [(c.job["title"], jobs.job_country(c.job, history.places)) for c in group]
    kept: list[tuple[dict[str, Any], jobs.Origin]] = []
    for candidate, (title, country) in zip(group, countries, strict=True):
        alike = (theirs for other, theirs in countries if theirs and history.similar_titles(other, title))
        origin = jobs.origin(country, alike)
        same = (other for other, theirs in kept if origin.fits(theirs))
        if twin := next((other for other in same if history.similar_titles(other["title"], title)), None):
            candidate.set_aside.append(
                Message.of(
                    "job.duplicate", "duplicate of job {id}: {title}", id=twin["id"], title=twin["title"]
                )
            )
        elif not candidate.set_aside:  # a job set aside is never the one that stays
            kept.append((candidate.job, origin))


def _unnamed_client(app: dict[str, Any]) -> frozenset[str]:
    """How an application's agency post describes its client, when the post names none."""
    employer, agency = employer_and_agency(f"{app['title']}\n{app['description']}", app["company"])
    return (
        client_description(app["title"], app["description"], agency.value)
        if agency and not employer
        else frozenset()
    )


def listing_keys(job: dict[str, Any]) -> list[tuple[str, str]]:
    """A job's listings as (source, source_id): the ATS job ids it was posted under."""
    return [(listing["source"], listing["source_id"]) for listing in job["listings"]]


def set_status(conn: sqlite3.Connection, application_id: int, **fields: str | None) -> None:
    """Set the status and add it to the history, with optionally note, date (default today) and source
    (default user)."""
    row = {"date": date.today().isoformat(), "note": None, "source": "user"}
    row |= {key: value for key, value in fields.items() if value is not None}
    conn.execute("UPDATE applications SET current_status = ? WHERE id = ?", (row["status"], application_id))
    conn.execute(
        "INSERT INTO application_events (application_id, status, date, note, source) VALUES (?, ?, ?, ?, ?)",
        (application_id, row["status"], row["date"], row["note"], row["source"]),
    )


def application_key(app: dict[str, Any], forms: frozenset[str], places: Gazetteer) -> tuple[str, ...]:
    """Title, employer and city ("" when unknown): an application's name when it is not tracked by job."""
    return (
        normalize(app["title"]),
        normalize_company(app["company"] or "", forms),
        city(app["location"], places),
    )


Roles = dict[tuple[str, ...], list[tuple[str, dict[str, Any]]]]


def index_roles(apps: list[dict[str, Any]], forms: frozenset[str], places: Gazetteer) -> Roles:
    """Applications by title and employer, each with its city key."""
    roles: Roles = {}
    for app in apps:
        key = application_key(app, forms, places)
        roles.setdefault(key[:2], []).append((key[2], app))
    return roles


def same_role(roles: Roles, key: tuple[str, ...]) -> list[dict[str, Any]]:
    """The applications a name means: with a city, that city's, else those with no city; without, any."""
    found = roles.get(key[:2], [])
    if not key[2]:
        return [app for _, app in found]
    exact = [app for where, app in found if where == key[2]]
    return exact or [app for where, app in found if not where]


def find_application(conn: sqlite3.Connection, job_id: int | None, named: dict[str, Any]) -> int | None:
    """The application for this job, or else the one its name means (see same_role): by job_id, only one
    with no job, else a new one; by name, several are refused."""
    if job_id is not None:
        row = conn.execute("SELECT id FROM applications WHERE job_id = ?", (job_id,)).fetchone()
        if row:
            return int(row["id"])
    forms, places = matchers(conn)
    roles = index_roles(load_applications(conn), forms, places)
    found = same_role(roles, application_key(named, forms, places))
    if job_id is not None:
        unlinked = [app for app in found if app["job_id"] is None]
        return int(unlinked[0]["id"]) if len(unlinked) == 1 else None
    company, title = named["company"], named["title"]
    if len(found) > 1 and company:
        message = (
            "you applied to {count} jobs titled {title} at {company}: name the one with its job_id or city"
        )
        raise SettingError(t("track.ambiguous", message, count=len(found), title=title, company=company))
    if len(found) > 1:
        message = "you applied to {count} jobs titled {title} with no company: name the one with its job_id"
        raise SettingError(t("track.ambiguous_no_company", message, count=len(found), title=title))
    return int(found[0]["id"]) if found else None


def get_application(conn: sqlite3.Connection, application_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM applications WHERE id = ?", (application_id,)).fetchone()
    events = conn.execute(
        "SELECT status, date, note, source FROM application_events WHERE application_id = ? ORDER BY id",
        (application_id,),
    )
    return dict(row) | {"history": [dict(event) for event in events]}


def create_application(conn: sqlite3.Connection, row: dict[str, Any], note: str | None) -> int:
    marks = ", ".join("?" * len(row))
    cursor = conn.execute(f"INSERT INTO applications ({', '.join(row)}) VALUES ({marks})", list(row.values()))  # noqa: S608 - column names come from this module and history.COLUMNS
    application_id = inserted_id(cursor)
    status = row["current_status"]  # any status but applied is news of today, not of the applied date
    day = row.get("applied_at") if status == "applied" else None
    set_status(conn, application_id, status=status, note=note, date=day)
    return application_id


def _update(
    conn: sqlite3.Connection, application_id: int, given: dict[str, Any], update: TrackApplication
) -> None:
    """Apply the changes; a new status (or a note) is appended to the history, nothing is deleted. A city
    fills one the application lacks."""
    row = conn.execute(
        "SELECT current_status, location, job_id, listings FROM applications WHERE id = ?", (application_id,)
    ).fetchone()
    if row["listings"] and row["job_id"] == given.get("job_id"):
        del given["listings"]  # those you applied through, even if they have moved to another job
    if row["location"] is None and update.location:
        given["location"] = update.location
    status = update.status or row["current_status"]
    if status != row["current_status"] or update.note:
        set_status(conn, application_id, status=status, note=update.note)
    if given:
        assignments = ", ".join(f"{name} = ?" for name in given)
        conn.execute(f"UPDATE applications SET {assignments} WHERE id = ?", (*given.values(), application_id))  # noqa: S608 - column names come from this module


def track(store: Store, update: TrackApplication) -> dict[str, Any]:
    """Create the application, or update it and add its status change to the history."""
    conn = store.conn
    company, title, via = update.company, update.title, None
    linked: dict[str, Any] = {}
    if update.job_id is not None:
        job = require_job(conn, update.job_id)
        via = source_name(job["listings"][0]["source"], installed_infos()) if job["listings"] else None
        company, title = job["company"], job["title"]
        update = update.model_copy(update={"location": job["location"]})
        linked = {"job_id": update.job_id, "listings": json.dumps(listing_keys(job))}
    if not title:
        raise SettingError(t("track.need_job", "give a job_id, or the title and company of the job"))
    given = {
        name: value.isoformat() if isinstance(value, date) else value
        for name in ("applied_at", "channel", "contact", "resume_label", "notes", "next_action_at")
        if (value := getattr(update, name)) is not None
    }
    named = {"company": company, "title": title, "location": update.location}
    with conn:
        found = find_application(conn, update.job_id, named)
        if found is None:
            row = {"applied_at": date.today().isoformat(), **given, **named, "via": via, **linked}
            found = create_application(
                conn, row | {"current_status": update.status or "applied"}, update.note
            )
        else:
            _update(conn, found, given | linked, update)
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
