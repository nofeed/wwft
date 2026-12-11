"""R1 and G1: refusal reasons, the changes they propose, and the log of everything learned, with undo.

A proposal changes nothing. Confirming it applies one setting change through the logged write path with
source `learned`, so `undo_change` and `revert_learning` share one path.
"""

import json
import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, Field

from wwft import lists
from wwft.applications import require_job
from wwft.db import inserted_id, now
from wwft.messages import t
from wwft.settings import SettingError, Store, apply_setting, current, undo_change

RefusalReason = Literal[
    "salary_too_low", "wrong_stack", "wrong_seniority", "location_or_remote", "contract_type", "language",
    "company", "agency", "sector", "already_applied_or_duplicate", "not_interested", "other",
]  # fmt: skip


class Refusal(BaseModel):
    job_id: int
    reasons: list[RefusalReason] = Field(min_length=1)
    text: str | None = None


def _floor_above(conn: sqlite3.Connection, job: dict[str, Any]) -> dict[str, Any] | None:
    floor, pay = current(conn, "salary_floor"), job["salary_max"] or job["salary_min"]
    if floor and pay and job["currency"] == floor["currency"] and pay >= floor["amount"]:
        value = {"amount": int(pay) + 1, "currency": floor["currency"]}
        return {"setting": "salary_floor", "value": value, "was": floor}
    return None


def _list_entry(kind: str, value: str | None, why: str) -> dict[str, Any] | None:
    if not value:
        return None
    return {"which": "blacklist", "action": "add", "kind": kind, "value": value, "reason": why}


def _proposal(
    conn: sqlite3.Connection, refusal: Refusal, reason: str, job: dict[str, Any]
) -> tuple[str, dict[str, Any]] | None:
    """What a refusal reason asks to change, from settings that exist; the rest is only recorded."""
    why = f"refused job {job['id']}: {reason}"
    if reason in ("company", "agency"):
        entry = _list_entry(reason, job["company"], why)
    elif reason == "sector":
        entry = _list_entry("keyword", refusal.text, why)
    else:
        floor = _floor_above(conn, job) if reason == "salary_too_low" else None
        return ("setting", floor) if floor else None
    if entry is None or lists.has_entry(conn, lists.ListChange(**entry)):
        return None
    return "list_entry", entry


def _describe(kind: str, payload: dict[str, Any]) -> str:
    if kind == "migration":
        message = "moved your old deal breakers and platform denylist into {count} blacklist entries"
        return t("learned.migration", message, count=len(payload["entries"]))
    if kind == "list_entry":
        message = "add {kind} {value} to your {which}"
        return t(
            "learned.list_entry",
            message,
            kind=payload["kind"],
            value=payload["value"],
            which=payload["which"],
        )
    return t(
        "learned.setting",
        "set {setting} to {value}",
        setting=payload["setting"],
        value=json.dumps(payload["value"]),
    )


def _propose(
    conn: sqlite3.Connection, kind: str, payload: dict[str, Any], evidence: dict[str, Any]
) -> dict[str, Any] | None:
    body = json.dumps(payload, sort_keys=True)
    if conn.execute(
        "SELECT 1 FROM learned_rules WHERE payload = ? AND status = 'proposed'", (body,)
    ).fetchone():
        return None
    cursor = conn.execute(
        "INSERT INTO learned_rules (kind, payload, evidence, status, created_at) "
        "VALUES (?, ?, ?, 'proposed', ?)",
        (kind, body, json.dumps(evidence), now()),
    )
    return {"id": inserted_id(cursor), "proposal": _describe(kind, payload)}


def record_refusal(store: Store, refusal: Refusal) -> dict[str, Any]:
    """Store why a job was refused and propose the list or setting change each reason suggests."""
    conn = store.conn
    job = require_job(conn, refusal.job_id)
    with conn:
        cursor = conn.execute(
            "INSERT INTO feedback (job_id, signal, reasons, text, created_at) VALUES (?, 'refused', ?, ?, ?)",
            (refusal.job_id, json.dumps(refusal.reasons), refusal.text, now()),
        )
        evidence = {"job_ids": [refusal.job_id], "reasons": refusal.reasons, "text": refusal.text}
        found = (_proposal(conn, refusal, reason, job) for reason in refusal.reasons)
        proposals = [p for found_one in found if found_one and (p := _propose(conn, *found_one, evidence))]
    return {
        "feedback_id": inserted_id(cursor),
        "proposals": proposals,
        "next": t(
            "learned.confirm", "Nothing changed. confirm_learning <id> applies a proposal; it can be undone"
        ),
    }


def _rule(conn: sqlite3.Connection, rule_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM learned_rules WHERE id = ?", (rule_id,)).fetchone()
    if row is None:
        raise SettingError(t("learned.no_rule", "no learned item {rule_id}", rule_id=rule_id))
    return row  # type: ignore[no-any-return]


def _report(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    payload, evidence = json.loads(row["payload"]), json.loads(row["evidence"])
    report: dict[str, Any] = {
        "id": row["id"],
        "kind": row["kind"],
        "status": row["status"],
        "what": _describe(row["kind"], payload),
        "evidence": evidence,
        "created_at": row["created_at"],
    }
    if row["change_id"] is None:
        return report
    change = conn.execute("SELECT * FROM preference_changes WHERE id = ?", (row["change_id"],)).fetchone()
    old, new = (
        None if change[key] is None else json.loads(change[key]) for key in ("old_value", "new_value")
    )
    status = "reverted" if change["undone"] else "active"
    undo = {} if change["undone"] else {"undo": t("learned.undo", "revert_learning {id}", id=row["id"])}
    return report | {"status": status, "diff": {"field": change["field"], "before": old, "after": new}} | undo


def _apply(store: Store, row: sqlite3.Row) -> int | None:
    """The change a proposal makes, in the caller's transaction; None when there is nothing left to change."""
    payload = json.loads(row["payload"])
    if row["kind"] == "list_entry":
        entry = lists.ListChange(**payload)
        return (
            None
            if lists.has_entry(store.conn, entry)
            else lists.apply_list_change(store, entry, "learned").change_id
        )
    if current(store.conn, payload["setting"]) != payload["was"]:
        message = "{setting} has changed since this was proposed: give the feedback again for a new proposal"
        raise SettingError(t("learned.stale", message, setting=payload["setting"]))
    evidence = [f"job {job_id}" for job_id in json.loads(row["evidence"])["job_ids"]]
    return apply_setting(store, payload["setting"], payload["value"], "learned", evidence).change_id


def confirm_learning(store: Store, rule_id: int) -> dict[str, Any]:
    """Apply one proposal as a learned settings change; the report carries its one-step undo.

    The change and the rule's new status commit together. An entry the user has since added by hand is
    not added twice: the proposal is just marked done.
    """
    row = _rule(store.conn, rule_id)
    if row["status"] != "proposed":
        raise SettingError(t("learned.applied", "learned item {rule_id} is already applied", rule_id=rule_id))
    with store.conn:
        change_id = _apply(store, row)
        store.conn.execute(
            "UPDATE learned_rules SET status = 'active', change_id = ? WHERE id = ?", (change_id, rule_id)
        )
    return _report(store.conn, _rule(store.conn, rule_id))


def list_learned(conn: sqlite3.Connection, since: str | None, kind: str | None) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM learned_rules WHERE created_at >= ? AND (kind = ? OR ? IS NULL) ORDER BY id",
        (since or "", kind, kind),
    )
    return [_report(conn, row) for row in rows]


def revert_learning(store: Store, target: int | Literal["all"]) -> list[dict[str, Any]]:
    """Undo one applied item, or every applied item, latest change first."""
    ids = (
        [
            row["id"]
            for row in store.conn.execute(
                "SELECT r.id FROM learned_rules r JOIN preference_changes c ON c.id = r.change_id "
                "WHERE c.undone = 0 ORDER BY r.change_id DESC"
            )
        ]
        if target == "all"
        else [target]
    )
    for rule_id in ids:
        row = _rule(store.conn, rule_id)
        if row["change_id"] is None:
            message = "learned item {rule_id} was never applied"
            raise SettingError(t("learned.not_applied", message, rule_id=rule_id))
        undo_change(store, row["change_id"])
    return [_report(store.conn, _rule(store.conn, rule_id)) for rule_id in ids]
