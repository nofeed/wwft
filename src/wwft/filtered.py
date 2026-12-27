"""list_filtered: the jobs the latest search set aside, each with every reason and what would change it."""

import json
import sqlite3
from typing import Any

from pydantic import BaseModel, Field

from wwft.contracts import ReasonCode, ResultRow, SetAsideCode
from wwft.db import inserted_id, now
from wwft.layers import check_layer
from wwft.messages import Message, t
from wwft.settings import SettingError

_CHANGES: dict[ReasonCode, Message] = {
    ReasonCode.DEAL_BREAKER: Message.of(
        "filtered.change_deal_breaker", "Remove the entry from your blacklist with update_list."
    ),
    ReasonCode.EXCLUDED_ROLE_FAMILY: Message.of(
        "filtered.change_excluded_role_family", "Remove the family from excluded_families."
    ),
    ReasonCode.EXCLUDED_STACK: Message.of(
        "filtered.change_excluded_stack", "Remove the stack from excluded_primary_stack."
    ),
    ReasonCode.BELOW_MATCH_THRESHOLD: Message.of(
        "filtered.change_below_match_threshold", "Lower the search's min_match."
    ),
    ReasonCode.REGION_RESTRICTED: Message.of(
        "filtered.change_region_restricted",
        "Add the region to work_rights if you can work there, or turn off "
        "remote.respect_region_restrictions.",
    ),
    ReasonCode.REMOTE_NAMED_COUNTRY: Message.of(
        "filtered.change_remote_named_country",
        "Add the country itself to work_rights if you can work there, or set remote.named_country to ignore.",
    ),
    ReasonCode.NOT_ELIGIBLE: Message.of(
        "filtered.change_not_eligible", "Add the country to work_rights if you can work there."
    ),
    ReasonCode.REQUIRED_LANGUAGE: Message.of(
        "filtered.change_required_language", "Add the language to spoken_languages if you speak it."
    ),
    ReasonCode.AD_LANGUAGE: Message.of(
        "filtered.change_ad_language", "Remove the language from filters.hide_ad_languages."
    ),
    ReasonCode.BELOW_SALARY_FLOOR: Message.of(
        "filtered.change_below_salary_floor", "Lower salary_floor, or raise salary.floor_tolerance_pct."
    ),
    ReasonCode.BELOW_DAY_RATE_FLOOR: Message.of(
        "filtered.change_below_day_rate_floor", "Lower day_rate_floor."
    ),
    ReasonCode.EXCLUDED_SENIORITY: Message.of(
        "filtered.change_excluded_seniority", "Remove the level from excluded_seniority."
    ),
    ReasonCode.EXCLUDED_CONTRACT_TYPE: Message.of(
        "filtered.change_excluded_contract_type", "Remove the contract type from excluded_contract_type."
    ),
    ReasonCode.BLACKLISTED: Message.of("filtered.change_blacklisted", "Remove the entry with update_list."),
    ReasonCode.ALREADY_APPLIED: Message.of(
        "filtered.change_already_applied", "If it is not the job you applied to, show it anyway."
    ),
    ReasonCode.ALREADY_REJECTED: Message.of(
        "filtered.change_already_rejected",
        "A rejection stops counting after applications.reapply_after_days.",
    ),
    ReasonCode.DUPLICATE: Message.of(
        "filtered.change_duplicate", "Look at the job it duplicates; if they differ, show it anyway."
    ),
    ReasonCode.PROBABLY_CLOSED: Message.of(
        "filtered.change_probably_closed", "If you know it is still open, show it anyway."
    ),
    ReasonCode.CLOSED: Message.of("filtered.change_closed", "If you know it is still open, show it anyway."),
    ReasonCode.BELOW_MIN_VERIFICATION: Message.of(
        "filtered.change_below_min_verification", "Lower min_verification."
    ),
    ReasonCode.RESERVED_CATEGORY: Message.of(
        "filtered.change_reserved_category", "Check protected_category, in a terminal (wwft set)."
    ),
    ReasonCode.EVERGREEN: Message.of("filtered.change_evergreen", "Turn off filters.hide_evergreen."),
    ReasonCode.NO_QUERY_MATCH: Message.of("filtered.change_no_query_match", "Change the query."),
    ReasonCode.OTHER_FAMILY: Message.of("filtered.change_other_family", "Add the family to role_families."),
    ReasonCode.NEEDS_STACK: Message.of(
        "filtered.change_needs_stack", "Add the skill to your skills if you have it."
    ),
    ReasonCode.WORK_MODE: Message.of("filtered.change_work_mode", "Change remote."),
    ReasonCode.OUTSIDE_LOCATIONS: Message.of(
        "filtered.change_outside_locations", "Add the place to locations, or raise location.max_commute_km."
    ),
    ReasonCode.TOO_OLD: Message.of("filtered.change_too_old", "Raise the search's posted_within_days."),
}


def record_run(conn: sqlite3.Connection, search: str | None, set_aside: list[ResultRow]) -> None:
    """Only the latest run per saved search (or of unsaved searches) is kept; older rows go with their run."""
    with conn:
        conn.execute("DELETE FROM filter_runs WHERE search IS ?", (search,))
        run = inserted_id(
            conn.execute("INSERT INTO filter_runs (search, ran_at) VALUES (?, ?)", (search, now()))
        )
        conn.executemany(
            "INSERT INTO filter_results (run, job_id, row) VALUES (?, ?, ?)",
            [(run, row.id, row.model_dump_json(exclude_unset=True)) for row in set_aside],
        )


def _latest_run(conn: sqlite3.Connection, search: str | None) -> sqlite3.Row:
    if search is not None:
        check_layer(conn, f"search:{search}")
    run: sqlite3.Row | None = conn.execute(
        "SELECT id, search, ran_at FROM filter_runs WHERE ? IS NULL OR search = ? ORDER BY id DESC LIMIT 1",
        (search, search),
    ).fetchone()
    if run is None:
        raise SettingError(t("filtered.no_run", "Nothing to list yet: run the search first."))
    return run


def _reasons(row: dict[str, Any]) -> list[dict[str, Any]]:
    return [aside | {"what_would_change": _CHANGES[aside["code"]].render()} for aside in row["set_aside"]]


def _entry(row: dict[str, Any]) -> dict[str, Any]:
    entry = {key: row.get(key) for key in ("id", "title", "company", "score")} | {"set_aside": _reasons(row)}
    checked = "verification_method" in row  # only a job the verify stage checked
    return entry | ({"verification_explanation": row["verification_explanation"]} if checked else {})


class FilteredQuery(BaseModel):
    saved_search: str | None = None  # default: the latest search, saved or not
    reason: SetAsideCode | None = None
    show_anyway: list[int] = Field(default_factory=list)
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


def list_filtered(conn: sqlite3.Connection, query: FilteredQuery) -> dict[str, Any]:
    """The latest run's set-aside jobs, best score first; those in show_anyway as the full result row."""
    run = _latest_run(conn, query.saved_search)
    found = conn.execute("SELECT row FROM filter_results WHERE run = ?", (run["id"],))
    rows = sorted((json.loads(r["row"]) for r in found), key=lambda row: row.get("score") or 0, reverse=True)
    missing = set(query.show_anyway) - {row["id"] for row in rows}
    if missing:
        message = "not set aside by that search: {ids}"
        raise SettingError(t("filtered.not_set_aside", message, ids=", ".join(map(str, sorted(missing)))))
    listed = [
        row
        for row in rows
        if row["id"] not in query.show_anyway
        and (query.reason is None or query.reason in {a["code"] for a in row["set_aside"]})
    ]
    end = query.offset + query.limit
    return {
        "search": run["search"],
        "ran_at": run["ran_at"],
        "total": len(listed),
        "jobs": [_entry(row) for row in listed[query.offset : end]],
        "next_offset": end if end < len(listed) else None,
        "shown_anyway": [row for row in rows if row["id"] in query.show_anyway],
    }


def set_aside_runs(conn: sqlite3.Connection, job_id: int) -> list[dict[str, Any]]:
    """Each kept search run that set the job aside, latest first, with its reasons."""
    found = conn.execute(
        "SELECT r.search, r.ran_at, f.row FROM filter_results f JOIN filter_runs r ON r.id = f.run "
        "WHERE f.job_id = ? ORDER BY r.id DESC",
        (job_id,),
    )
    return [
        {"search": run["search"], "ran_at": run["ran_at"], "set_aside": _reasons(json.loads(run["row"]))}
        for run in found
    ]
