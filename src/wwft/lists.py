"""L1: the black and white lists, kept as settings (every edit logged and undoable), and the `lists` stage."""

import sqlite3
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel

from wwft import applications
from wwft.claims import normalize, phrase_pattern
from wwft.companies import legal_forms, normalize_company
from wwft.db import now
from wwft.messages import Message, t
from wwft.packs import NonEmpty
from wwft.pipeline import Candidate, PipelineContext
from wwft.settings import Change, ListKind, SettingError, Store, active_packs, current, set_setting

ListName = Literal["blacklist", "whitelist"]


class ListChange(BaseModel):
    which: ListName
    action: Literal["add", "remove"]
    kind: ListKind
    value: NonEmpty
    reason: str | None = None


def _setting(which: ListName) -> str:
    return f"lists.{which}"


def get_lists(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    return {which: current(conn, _setting(which)) for which in ("blacklist", "whitelist")}


def _same(entry: dict[str, Any], change: ListChange) -> bool:
    return entry["kind"] == change.kind and normalize(entry["value"]) == normalize(change.value)


def has_entry(conn: sqlite3.Connection, change: ListChange) -> bool:
    return any(_same(entry, change) for entry in current(conn, _setting(change.which)))


def update_list(store: Store, change: ListChange, source: Literal["user", "learned"]) -> Change:
    """Add or remove one entry through the logged settings path; the result's change id undoes it."""
    entries = current(store.conn, _setting(change.which))
    listed = has_entry(store.conn, change)
    if change.action == "add" and listed:
        raise SettingError(t("list.exists", "{value} is already on your {which}", **change.model_dump()))
    if change.action == "remove" and not listed:
        raise SettingError(t("list.missing", "{value} is not on your {which}", **change.model_dump()))
    if change.action == "add":
        new = {"kind": change.kind, "value": change.value, "reason": change.reason}
        entries = [*entries, new | {"added_at": now(), "source": source}]
    else:
        entries = [entry for entry in entries if not _same(entry, change)]
    return set_setting(store, _setting(change.which), entries, source)


def _company_hit(value: str, job: dict[str, Any], forms: frozenset[str]) -> bool:
    """The entry's words start the employer's name: "Acme S.p.A." also catches "Acme Italia Srl"."""
    wanted = normalize_company(value, forms).split()
    employer = normalize_company(job["company"] or "", forms).split()
    return bool(employer) and employer[: len(wanted)] == wanted


def _platform_hit(value: str, job: dict[str, Any], names: dict[str, str]) -> bool:
    for listing in job["listings"]:
        host = (urlsplit(listing["url"]).hostname or "").lower()
        if value in (normalize(listing["source"]), normalize(names.get(listing["source"], ""))):
            return True
        if value.replace(" ", "") in host:
            return True
    return False


def _matches(
    entry: dict[str, Any], job: dict[str, Any], forms: frozenset[str], names: dict[str, str]
) -> bool:
    kind, value = entry["kind"], normalize(entry["value"])
    if kind == "company":
        return _company_hit(entry["value"], job, forms)
    if kind == "platform":
        return _platform_hit(value, job, names)
    text = f"{job['title']} {job['description']}" + (f" {job['company']}" if kind == "agency" else "")
    return phrase_pattern(value).search(normalize(text)) is not None


def _hit(
    entries: list[dict[str, Any]], job: dict[str, Any], forms: frozenset[str], names: dict[str, str]
) -> dict[str, Any] | None:
    return next((entry for entry in entries if _matches(entry, job, forms, names)), None)


def _blacklisted(entry: dict[str, Any]) -> Message:
    why = f" ({entry['reason']})" if entry["reason"] else ""
    return Message.of(
        "job.blacklisted",
        "blacklisted: {kind} {value}{why}. Remove it with update_list to see this job",
        kind=entry["kind"],
        value=entry["value"],
        why=why,
    )


async def apply_lists(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    """Set aside blacklisted, already applied and duplicate jobs; flag whitelisted ones."""
    conn = ctx.store.conn
    forms = legal_forms(active_packs(conn))
    lists = get_lists(conn)
    history = applications.load_applications(conn)
    for candidate in candidates:
        job = candidate.job
        if white := _hit(lists["whitelist"], job, forms, ctx.names):
            candidate.flags.append(
                Message.of(
                    "job.whitelisted", "whitelisted: {kind} {value}", kind=white["kind"], value=white["value"]
                )
            )
        elif black := _hit(lists["blacklist"], job, forms, ctx.names):
            candidate.set_aside = _blacklisted(black)
        if not candidate.set_aside:
            candidate.set_aside = applications.history_message(job, history, forms, ctx.names)
    applications.set_aside_duplicates(candidates, forms)
    return candidates
