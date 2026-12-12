"""Saved searches, named profiles and the layered view of every setting."""

import json
import re
import sqlite3
from typing import Any

from wwft.contracts import SearchFilters
from wwft.db import now, set_meta
from wwft.layers import (
    ACTIVE_PROFILE_KEY,
    GLOBAL,
    LayerError,
    check_layer,
    field_key,
    layers_for,
    split_key,
    using,
)
from wwft.messages import t
from wwft.search import first_page, run_search
from wwft.settings import PREFERENCES, PROFILE_FIELDS, SETTINGS, Setting, Store, resolve, set_settings

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def _checked_name(name: str) -> str:
    if not NAME.fullmatch(name):
        message = "{name!r} is not a usable name: use lowercase letters, digits, - and _"
        raise LayerError(t("layer.bad_name", message, name=name))
    return name


def create_profile(store: Store, name: str) -> dict[str, Any]:
    with store.conn:
        store.conn.execute(
            "INSERT INTO profiles (name, created_at) VALUES (?, ?) ON CONFLICT(name) DO NOTHING",
            (_checked_name(name), now()),
        )
    return {"profile": name}


def list_profiles(conn: sqlite3.Connection) -> dict[str, Any]:
    active = conn.execute("SELECT value FROM meta WHERE key = ?", (ACTIVE_PROFILE_KEY,)).fetchone()
    return {
        "profiles": [row["name"] for row in conn.execute("SELECT name FROM profiles ORDER BY name")],
        "active": active["value"] if active else None,
    }


def set_active_profile(store: Store, name: str) -> dict[str, Any]:
    check_layer(store.conn, f"profile:{name}")
    set_meta(store.conn, ACTIVE_PROFILE_KEY, name)
    return list_profiles(store.conn)


def save_search(store: Store, name: str, filters: SearchFilters) -> dict[str, Any]:
    if filters.profile:
        check_layer(store.conn, f"profile:{filters.profile}")
    with store.conn:
        store.conn.execute(
            "INSERT INTO saved_searches (name, filters, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET filters = excluded.filters",
            (_checked_name(name), filters.model_dump_json(exclude={"cursor"}), now()),
        )
    return {"saved_search": name, "filters": filters.model_dump(mode="json", exclude={"cursor"})}


def list_saved_searches(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute("SELECT name, filters FROM saved_searches ORDER BY name")
    return {"saved_searches": [{"name": r["name"], "filters": json.loads(r["filters"])} for r in rows]}


def delete_saved_search(store: Store, name: str) -> dict[str, Any]:
    check_layer(store.conn, f"search:{name}")
    prefix = f"search:{name}/"
    with store.conn:
        store.conn.execute("DELETE FROM preferences WHERE substr(field, 1, ?) = ?", (len(prefix), prefix))
        store.conn.execute(
            "UPDATE preference_changes SET undone = 1 WHERE substr(field, 1, ?) = ?", (len(prefix), prefix)
        )
        store.conn.execute("DELETE FROM saved_searches WHERE name = ?", (name,))
    return {"deleted": name}


def _seen(conn: sqlite3.Connection, name: str) -> set[int]:
    rows = conn.execute("SELECT job_ids FROM search_runs WHERE search = ?", (name,))
    return {job_id for row in rows for job_id in json.loads(row["job_ids"])}


async def run_saved_search(store: Store, name: str, only_new: bool) -> dict[str, Any]:
    check_layer(store.conn, f"search:{name}")
    saved = store.conn.execute("SELECT filters FROM saved_searches WHERE name = ?", (name,)).fetchone()
    requested = SearchFilters.model_validate_json(saved["filters"])
    with using(layers_for(store.conn, requested.profile, name)):
        filters, body = await run_search(store, requested)
        if only_new:
            seen = _seen(store.conn, name)
            unseen = [job for job in body["jobs"] if job["id"] not in seen]
            body = body | {"jobs": unseen, "already_seen": len(body["jobs"]) - len(unseen)}
        page = first_page(store, filters, body)
        with store.conn:
            store.conn.execute(
                "INSERT INTO search_runs (search, ran_at, job_ids) VALUES (?, ?, ?)",
                (name, now(), json.dumps([job["id"] for job in page["jobs"]])),
            )
        return page


def _effective(
    conn: sqlite3.Connection, specs: list[Setting], profile: str | None, search: str | None
) -> list[tuple[Setting, str, Any, str]]:
    with using(layers_for(conn, profile, search)):
        return [(spec, *resolve(conn, spec.name)) for spec in specs]


def get_config(conn: sqlite3.Connection, profile: str | None, search: str | None) -> dict[str, Any]:
    """Every setting's effective value and the layer it comes from, as a search under these layers sees it."""
    found = _effective(conn, PREFERENCES, profile, search)
    return {spec.name: {"value": spec.shown(value), "layer": layer} for spec, layer, value, _ in found}


def get_profile(conn: sqlite3.Connection, profile: str | None) -> dict[str, Any]:
    """The profile fields as the named or active profile sees them, each with its layer and who set it."""
    found = _effective(conn, [SETTINGS[name] for name in PROFILE_FIELDS], profile, None)
    return {
        spec.name: {"value": spec.shown(value), "layer": layer, "source": source}
        for spec, layer, value, source in found
    }


def save_profile(store: Store, fields: dict[str, Any], profile: str | None) -> dict[str, Any]:
    """Set the profile fields given, globally or as overrides of a named profile; null marks one unknown."""
    layer = f"profile:{profile}" if profile else GLOBAL
    check_layer(store.conn, layer)
    other = [name for name in fields if name not in PROFILE_FIELDS]
    message = "not a profile field; the fields are {fields}"
    refused = {name: t("profile.unknown_field", message, fields=", ".join(PROFILE_FIELDS)) for name in other}
    given = {field_key(layer, name): value for name, value in fields.items() if name in PROFILE_FIELDS}
    refused |= {split_key(key)[1]: why for key, why in set_settings(store, given, "user").items()}
    return {"refused": refused, "profile": get_profile(store.conn, profile)}
