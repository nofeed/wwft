"""Setup steps shared by `wwft init` and the `setup` MCP tool."""

import sqlite3
from typing import Any

from wwft import extract
from wwft.claims import Claim, quotes_found
from wwft.db import get_meta, set_meta
from wwft.eligibility import hiring_places, rights_for
from wwft.layers import LayerError
from wwft.packs import MarketPack, PackError, all_families, esco_build, installed_packs, markets_for
from wwft.resume import Resume, ResumeError, latest_resume, load_resume, store_resume
from wwft.settings import (
    SETTINGS,
    SettingError,
    Store,
    active_packs,
    current,
    keys_configured,
    preference_rows,
    set_setting,
    setup_complete,
    taxonomy_packs,
    terminal_only,
    unknown_fields,
)

# What a resume can state; the rest (sources, rate limits, ranking) only the user sets.
RESUME_FIELDS = ("role_families", "skills", "locations", "remote", "salary_floor", "spoken_languages")
SKILLS_PREFILLED_KEY = "skills_prefilled_for"
USER_ERRORS = (ResumeError, SettingError, PackError, LayerError)


def import_resume(store: Store, source: str) -> Resume:
    resume = load_resume(source, current(store.conn, "resume.max_download_mb"))
    store_resume(store, resume)
    return resume


def check_claims(claims: list[Claim], resume_text: str) -> tuple[list[Claim], list[str]]:
    """Split claims into those whose every quote is in the resume and the fields of the rest."""
    accepted, rejected = [], []
    for claim in claims:
        if claim.field in RESUME_FIELDS and quotes_found(claim, resume_text):
            accepted.append(claim)
        else:
            rejected.append(claim.field)
    return accepted, rejected


def setup_guide(store: Store) -> dict[str, Any]:
    families = all_families(taxonomy_packs(store.conn))
    return {
        "settings": {
            name: terminal_only(name) if spec.sensitive else spec.help for name, spec in SETTINGS.items()
        },
        "role_families": [f.model_dump(include={"id", "name", "description"}) for f in families],
        "blacklist": "ask for companies, platforms and keywords to set aside; add each with update_list",
    }


def status(store: Store) -> dict[str, Any]:
    return {
        "setup_complete": setup_complete(store.conn),
        "unknown_fields": unknown_fields(store.conn),
        "preferences": preference_rows(store.conn),
        "keys_configured": keys_configured(store.paths),
        "esco_packs": {
            pack.id: (built or {}).get("fetched_at", "missing: run `wwft pack build`")
            for pack in active_packs(store.conn)
            for built in [esco_build(pack.id)]
        },
    }


def prefill_skills(store: Store) -> None:
    """Skills from the stored resume, once per resume, never over a call the user made."""
    resume = latest_resume(store)
    if (
        resume is None
        or get_meta(store.conn, SKILLS_PREFILLED_KEY) == resume["sha256"]
        or current(store.conn, "skills") is not None
        or store.conn.execute(
            "SELECT 1 FROM preference_changes WHERE field = 'skills' AND source IN ('user', 'undo')"
        ).fetchone()
    ):
        return
    accepted, _ = check_claims([c for c in [extract.skills(resume["text"])] if c], resume["text"])
    for claim in accepted:
        set_setting(store, claim.field, claim.value, "prefill", claim.quotes)
    set_meta(store.conn, SKILLS_PREFILLED_KEY, resume["sha256"])


def _from_locations(conn: sqlite3.Connection, field: str, packs: list[MarketPack]) -> dict[str, list[str]]:
    """While `field` is unknown: each pack your locations name, and the locations it matched."""
    locations = current(conn, "locations")
    if current(conn, field) is not None or not locations:
        return {}
    return markets_for(locations, packs)


def _evidence(found: dict[str, list[str]]) -> list[str]:
    return list(dict.fromkeys(where for matched in found.values() for where in matched))


def markets_from_locations(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
    """While markets is unknown: every pack whose places your locations name, and those locations."""
    found = _from_locations(conn, "markets", installed_packs())
    return list(found), _evidence(found)


def work_rights_from_locations(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
    """While work_rights is unknown: what your locations' countries suggest, and those locations.

    A location counts through a pack's place or a country's own name ("Germany"). Only proposed:
    nationality and permits aren't on a resume, so the user confirms it.
    """
    if current(conn, "work_rights") is not None:
        return [], []
    packs = installed_packs()
    found = _from_locations(conn, "work_rights", packs)
    countries = [pack.country.lower() for pack in packs if pack.id in found]
    named = hiring_places((pack.region_names for pack in packs), {})
    for where in current(conn, "locations") or []:
        for covered in named.named(where):
            if len(covered) == 1:
                countries += covered
                found.setdefault("named", []).append(where)
    return rights_for(countries), _evidence(found)


def derive_markets(store: Store) -> list[str]:
    """Set markets from your locations, logged with the locations' own source; the caller confirms it.

    Returns the markets set, or [] when markets was known or nothing matched.
    """
    markets, evidence = markets_from_locations(store.conn)
    if markets:
        set_setting(store, "markets", markets, preference_rows(store.conn)["locations"]["source"], evidence)
    return markets
