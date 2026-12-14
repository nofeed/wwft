"""L1: the black and white lists, per layer in their own table, and the `lists` stage."""

import sqlite3
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from wwft import applications, jobs
from wwft.claims import normalize, phrase_pattern
from wwft.companies import normalize_company
from wwft.db import now
from wwft.layers import ACTIVE, GLOBAL, check_layer, layers_for, using
from wwft.messages import Message, t
from wwft.packs import NonEmpty, installed_packs
from wwft.pipeline import Candidate, PipelineContext
from wwft.settings import SettingError, Store, current
from wwft.sources import SourceInfo

ListName = Literal["blacklist", "whitelist"]
LISTS: tuple[ListName, ...] = ("blacklist", "whitelist")
EntrySource = Literal["user", "learned", "migration"]


class ListChange(BaseModel):
    which: ListName
    action: Literal["add", "remove"]
    kind: Literal["company", "agency", "keyword", "platform"]
    value: NonEmpty
    reason: str | None = None
    layer: str = GLOBAL


def layer_lists(conn: sqlite3.Connection, *layers: str) -> dict[str, list[dict[str, Any]]]:
    """The entries of these layers together, each with its layer."""
    marks = ", ".join("?" * len(layers))
    rows = conn.execute(f"SELECT * FROM list_entries WHERE layer IN ({marks}) ORDER BY id", layers)
    found: dict[str, list[dict[str, Any]]] = {which: [] for which in LISTS}
    for row in rows:
        found[row["list"]].append(dict(row))
    return found


def get_lists(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    """The lists in effect: every active layer's entries and the global ones."""
    return layer_lists(conn, *ACTIVE.get(), GLOBAL)


def lists_in_effect(conn: sqlite3.Connection, profile: str | None, search: str | None) -> dict[str, Any]:
    """get_lists under the named or active profile and saved search, as get_config reads settings."""
    with using(layers_for(conn, profile, search)):
        return get_lists(conn)


def find_entry(conn: sqlite3.Connection, change: ListChange) -> dict[str, Any] | None:
    """The same entry (kind and value, as normalised) on that list in that layer."""
    return next(
        (
            entry
            for entry in layer_lists(conn, change.layer)[change.which]
            if entry["kind"] == change.kind and normalize(entry["value"]) == normalize(change.value)
        ),
        None,
    )


def add_entry(
    conn: sqlite3.Connection, change: ListChange, source: EntrySource, learned_id: int | None = None
) -> None:
    conn.execute(
        "INSERT INTO list_entries (layer, list, kind, value, reason, added_at, source, learned_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (change.layer, change.which, change.kind, change.value, change.reason, now(), source, learned_id),
    )


def entry_label(change: ListChange) -> str:
    """The value, naming its layer when it isn't global: "casino (profile it)"."""
    return change.value if change.layer == GLOBAL else f"{change.value} ({change.layer.replace(':', ' ')})"


def apply_list_change(
    conn: sqlite3.Connection, change: ListChange, source: EntrySource, learned_id: int | None = None
) -> None:
    """update_list inside the caller's transaction; an error when there is nothing to add or remove."""
    check_layer(conn, change.layer)
    forms = applications.matchers(conn).forms
    if (
        change.action == "add"
        and change.kind in ("company", "agency")
        and normalize_company(change.value, forms) in forms
    ):
        message = "{value} is only a legal form, not a company name"
        raise SettingError(t("list.no_company", message, value=change.value))
    found = find_entry(conn, change)
    if change.action == "add":
        if found:
            raise SettingError(t("list.exists", "{value} is already on your {which}", **change.model_dump()))
        add_entry(conn, change, source, learned_id)
    elif found:
        conn.execute("DELETE FROM list_entries WHERE id = ?", (found["id"],))
    else:
        raise SettingError(t("list.missing", "{value} is not on your {which}", **change.model_dump()))


def update_list(store: Store, change: ListChange) -> dict[str, list[dict[str, Any]]]:
    """Add or remove one entry; the opposite call reverses it. The layer's lists as they are now."""
    with store.conn:
        apply_list_change(store.conn, change, "user")
    return layer_lists(store.conn, change.layer)


@dataclass(frozen=True)
class JobView:
    """What entries match against, computed once per job."""

    company_words: list[str]
    company_text: str
    text: str  # title and description
    sources: set[str]  # each listing's source id and display name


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
    )


def _matches(entry: dict[str, Any], view: JobView, forms: frozenset[str]) -> bool:
    """A company entry is the employer's whole name, legal form aside; a platform, the source id or name."""
    kind, value = entry["kind"], normalize(entry["value"])
    if kind == "company":
        wanted = normalize_company(entry["value"], forms).split()
        return bool(wanted) and view.company_words == wanted
    if kind == "platform":
        return value in view.sources
    text = view.company_text if kind == "agency" else view.text
    return phrase_pattern(value).search(text) is not None


def _hit(entries: list[dict[str, Any]], view: JobView, forms: frozenset[str]) -> dict[str, Any] | None:
    return next((entry for entry in entries if _matches(entry, view, forms)), None)


def _blacklisted(entry: dict[str, Any]) -> Message:
    why = f" ({entry['reason']})" if entry["reason"] else ""
    return Message.of(
        "job.blacklisted",
        "blacklisted: {kind} {value}{why}",
        kind=entry["kind"],
        value=entry["value"],
        why=why,
    )


async def apply_lists(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    """Set aside blacklisted, already applied and duplicate jobs; flag whitelisted ones."""
    conn = ctx.store.conn
    lists = get_lists(conn)
    gender = jobs.gender_forms(installed_packs())
    reapply = current(conn, "applications.reapply_after_days")
    common = applications.common_titles(conn, gender)
    apps = applications.load_applications(conn)
    history = applications.History(apps, applications.matchers(conn), gender, common, reapply)
    forms = history.forms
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
        if not candidate.set_aside and (found := history.message(candidate.job)):
            message, aside = found
            if aside:
                candidate.set_aside = message
            else:
                candidate.flags.append(message)
    applications.set_aside_duplicates(candidates, history)
    return candidates
