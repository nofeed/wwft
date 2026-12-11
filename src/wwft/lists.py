"""L1: the black and white lists, kept as settings (every edit logged and undoable), and the `lists` stage."""

import sqlite3
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel

from wwft import applications
from wwft.claims import normalize, phrase_pattern
from wwft.companies import normalize_company
from wwft.db import now
from wwft.messages import Message, t
from wwft.pipeline import Candidate, PipelineContext
from wwft.settings import (
    Change,
    ListKind,
    ListValue,
    SettingError,
    Source,
    Store,
    apply_setting,
    current,
)
from wwft.sources import SourceInfo

ListName = Literal["blacklist", "whitelist"]


class ListChange(BaseModel):
    which: ListName
    action: Literal["add", "remove"]
    kind: ListKind
    value: ListValue
    reason: str | None = None


def _setting(which: ListName) -> str:
    return f"lists.{which}"


def get_lists(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    return {which: current(conn, _setting(which)) for which in ("blacklist", "whitelist")}


def _same(entry: dict[str, Any], change: ListChange) -> bool:
    return entry["kind"] == change.kind and normalize(entry["value"]) == normalize(change.value)


def has_entry(conn: sqlite3.Connection, change: ListChange) -> bool:
    return any(_same(entry, change) for entry in current(conn, _setting(change.which)))


def _edited(conn: sqlite3.Connection, change: ListChange, source: Source) -> list[Any]:
    """The list as it would be after the change, or an error when there is nothing to add or remove."""
    entries = current(conn, _setting(change.which))
    listed = has_entry(conn, change)
    if change.action == "add" and listed:
        raise SettingError(t("list.exists", "{value} is already on your {which}", **change.model_dump()))
    if change.action == "remove" and not listed:
        raise SettingError(t("list.missing", "{value} is not on your {which}", **change.model_dump()))
    if change.action == "add":
        new = {"kind": change.kind, "value": change.value, "reason": change.reason}
        return [*entries, new | {"added_at": now(), "source": source}]
    return [entry for entry in entries if not _same(entry, change)]


def apply_list_change(store: Store, change: ListChange, source: Source) -> Change:
    """update_list inside the caller's transaction."""
    entries = _edited(store.conn, change, source)
    return apply_setting(store, _setting(change.which), entries, source)


def update_list(store: Store, change: ListChange, source: Source) -> Change:
    """Add or remove one entry through the logged settings path; the result's change id undoes it."""
    with store.conn:
        return apply_list_change(store, change, source)


@dataclass(frozen=True)
class JobView:
    """What entries match against, computed once per job."""

    company_words: list[str]
    company_text: str
    text: str  # title and description
    sources: set[str]
    hosts: list[str]


def _source_names(source: str, sources: dict[str, SourceInfo]) -> list[str]:
    return [source, sources[source].name] if source in sources else [source]


def _view(job: dict[str, Any], forms: frozenset[str], sources: dict[str, SourceInfo]) -> JobView:
    company = job["company"] or ""
    return JobView(
        normalize_company(company, forms).split(),
        normalize(company),
        normalize(f"{job['title']} {job['description']}"),
        {
            normalize(name)
            for listing in job["listings"]
            for name in _source_names(listing["source"], sources)
        },
        [(urlsplit(listing["url"]).hostname or "").lower() for listing in job["listings"]],
    )


def _host_hit(value: str, host: str) -> bool:
    """The entry is the host, one of its labels, or its parent domain: "lever" is not "clever.com"."""
    return host == value or host.endswith(f".{value}") or value in host.split(".")


def _matches(entry: dict[str, Any], view: JobView, forms: frozenset[str], whole: bool = True) -> bool:
    """`whole`: a company entry must be the employer's whole name; otherwise it may only start it."""
    kind, value = entry["kind"], normalize(entry["value"])
    if kind == "company":
        wanted = normalize_company(entry["value"], forms).split()
        return (
            bool(wanted)
            and view.company_words[: len(wanted)] == wanted
            and (not whole or len(view.company_words) == len(wanted))
        )
    if not value or not whole:
        return False
    if kind == "platform":
        return value in view.sources or any(_host_hit(value.replace(" ", ""), host) for host in view.hosts)
    text = view.company_text if kind == "agency" else view.text
    return phrase_pattern(value).search(text) is not None


def _hit(
    entries: list[dict[str, Any]], view: JobView, forms: frozenset[str], whole: bool = True
) -> dict[str, Any] | None:
    return next((entry for entry in entries if _matches(entry, view, forms, whole)), None)


def _blacklisted(entry: dict[str, Any]) -> Message:
    why = f" ({entry['reason']})" if entry["reason"] else ""
    return Message.of("job.blacklisted", "blacklisted", f"{entry['kind']} {entry['value']}{why}")


async def apply_lists(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    """Set aside blacklisted, already applied and duplicate jobs; flag whitelisted ones."""
    conn = ctx.store.conn
    forms = applications.employer_forms(conn)
    lists = get_lists(conn)
    history = applications.History(applications.load_applications(conn), forms)
    for candidate in candidates:
        if candidate.set_aside:  # an earlier stage's verdict stands
            continue
        view = _view(candidate.job, forms, ctx.sources)
        if white := _hit(lists["whitelist"], view, forms):
            candidate.flags.append(
                Message.of(
                    "job.whitelisted", "whitelisted: {kind} {value}", kind=white["kind"], value=white["value"]
                )
            )
        elif black := _hit(lists["blacklist"], view, forms):
            candidate.set_aside = _blacklisted(black)
        elif maybe := _hit(lists["blacklist"], view, forms, whole=False):
            text = "possibly a blacklisted company: {value}"
            candidate.flags.append(Message.of("job.blacklisted", text, value=maybe["value"]))
        if not candidate.set_aside and (found := history.message(candidate.job)):
            message, aside = found
            if aside:
                candidate.set_aside = message
            else:
                candidate.flags.append(message)
    applications.set_aside_duplicates(candidates, history)
    return candidates
