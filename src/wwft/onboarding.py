"""Setup steps shared by `wwft init` and the `setup` MCP tool."""

from typing import Any

from wwft.claims import Claim, quotes_found
from wwft.packs import PackError, all_families
from wwft.resume import Resume, ResumeError, load_resume, store_resume
from wwft.settings import (
    PREFERENCES,
    SETTINGS,
    SettingError,
    Store,
    active_packs,
    keys_configured,
    preference_rows,
    setup_complete,
    unknown_fields,
)

CLAIMABLE = {spec.name for spec in PREFERENCES}
USER_ERRORS = (ResumeError, SettingError, PackError)


def import_resume(store: Store, source: str) -> Resume:
    resume = load_resume(source)
    store_resume(store, resume)
    return resume


def check_claims(claims: list[Claim], resume_text: str) -> tuple[list[Claim], list[str]]:
    """Split claims into those whose every quote is in the resume and the fields of the rest."""
    accepted, rejected = [], []
    for claim in claims:
        if claim.field in CLAIMABLE and quotes_found(claim, resume_text):
            accepted.append(claim)
        else:
            rejected.append(claim.field)
    return accepted, rejected


def setup_guide(store: Store) -> dict[str, Any]:
    families = all_families(active_packs(store.conn))
    return {
        "settings": {name: spec.help for name, spec in SETTINGS.items()},
        "role_families": [f.model_dump(include={"id", "name", "description"}) for f in families],
    }


def status(store: Store) -> dict[str, Any]:
    return {
        "setup_complete": setup_complete(store.conn),
        "unknown_fields": unknown_fields(store.conn),
        "preferences": preference_rows(store.conn),
        "keys_configured": keys_configured(store.paths),
    }
