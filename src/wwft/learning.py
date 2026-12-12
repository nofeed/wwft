"""R1 and G1: refusal reasons, the changes they propose, and the log of everything learned, with undo.

A proposal changes nothing. Confirming applies it: a setting through the logged settings write with source
`learned`, so `undo_change` and `revert_learning` share one path; a list entry through the list write.
"""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from wwft import lists
from wwft.applications import require_job
from wwft.db import inserted_id, now
from wwft.layers import field_key, layers_for, split_key, using
from wwft.messages import t
from wwft.settings import SettingError, Store, apply_setting, apply_undo, current, resolve

RefusalReason = Literal[
    "salary_too_low", "wrong_stack", "wrong_seniority", "location_or_remote", "contract_type", "language",
    "company", "agency", "sector", "already_applied_or_duplicate", "not_interested", "other",
]  # fmt: skip


class Refusal(BaseModel):
    job_id: int
    reasons: list[RefusalReason] = Field(min_length=1)
    text: str | None = None


REFUSALS_FOR_A_FLOOR = 3
FLOOR_WINDOW = timedelta(days=90)


def _floor_above(conn: sqlite3.Connection) -> tuple[dict[str, Any], list[int]] | None:
    """A higher floor, for the layer the floor in effect comes from, and the jobs behind it: once three jobs
    refused as too low within 90 days paid at or above the floor (same currency), just above the lowest upper
    figure, up to the next thousand."""
    layer, floor = resolve(conn, "salary_floor")
    if not floor:
        return None
    since = (datetime.now(UTC) - FLOOR_WINDOW).isoformat()
    # TODO(lane B): the jobs table has no pay period, so "the same basis" is only checked as the currency.
    jobs = conn.execute(
        "SELECT j.id, coalesce(j.salary_max, j.salary_min) AS pay FROM feedback f "
        "JOIN jobs j ON j.id = f.job_id WHERE f.reasons LIKE '%\"salary_too_low\"%' AND f.created_at >= ? "
        "AND j.currency = ? AND pay >= ? GROUP BY j.id ORDER BY max(f.id) DESC LIMIT ?",
        (since, floor["currency"], floor["amount"], REFUSALS_FOR_A_FLOOR),
    ).fetchall()
    if len(jobs) < REFUSALS_FOR_A_FLOOR:
        return None
    pays = [job["pay"] for job in jobs]
    value = {"amount": -(-(int(min(pays)) + 1) // 1000) * 1000, "currency": floor["currency"]}
    setting = field_key(layer, "salary_floor")
    proposal = {"setting": setting, "value": value, "was": floor, "highest": int(max(pays))}
    return proposal, [job["id"] for job in jobs]


def _list_entry(kind: str, value: str | None, why: str) -> dict[str, Any]:
    return {"which": "blacklist", "action": "add", "kind": kind, "value": value, "reason": why}


def _proposal(
    conn: sqlite3.Connection, refusal: Refusal, reason: str, job: dict[str, Any]
) -> tuple[str, dict[str, Any], list[int]] | None:
    """What a refusal reason asks to change, from settings that exist, and the jobs it rests on; the rest is
    only recorded."""
    why = f"refused job {job['id']}: {reason}"
    if reason in ("company", "agency"):
        entry = _list_entry(reason, job["company"], why)
    elif reason == "sector":
        entry = _list_entry("keyword", refusal.text, why)
    else:
        floor = _floor_above(conn) if reason == "salary_too_low" else None
        return ("setting", *floor) if floor else None
    try:
        change = lists.ListChange.model_validate(entry)
    except ValidationError:  # no company, or a name with no letters, makes no entry
        return None
    return None if lists.find_entry(conn, change) else ("list_entry", change.model_dump(), [job["id"]])


def _describe(kind: str, payload: dict[str, Any]) -> str:
    if kind == "migration":
        values = ", ".join(entry["value"] for entry in payload["entries"])
        message = "moved your old {keys} into your blacklist: {values}"
        return t("learned.migration", message, keys=", ".join(payload["from"]), values=values)
    if kind == "list_entry":
        message = "add {kind} {value} to your {which}"
        return t(
            "learned.list_entry",
            message,
            kind=payload["kind"],
            value=payload["value"],
            which=payload["which"],
        )
    value = json.dumps(payload["value"])
    if "highest" in payload:
        message = "set {setting} to {value} (the highest of the three refused jobs paid {highest})"
        return t(
            "learned.floor", message, setting=payload["setting"], value=value, highest=payload["highest"]
        )
    return t("learned.setting", "set {setting} to {value}", setting=payload["setting"], value=value)


def _propose(
    conn: sqlite3.Connection, kind: str, payload: dict[str, Any], job_ids: list[int], refusal: Refusal
) -> dict[str, Any] | None:
    evidence = {"job_ids": job_ids, "reasons": refusal.reasons, "text": refusal.text}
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
    with conn, using(layers_for(conn, None)):
        cursor = conn.execute(
            "INSERT INTO feedback (job_id, signal, reasons, text, created_at) VALUES (?, 'refused', ?, ?, ?)",
            (refusal.job_id, json.dumps(refusal.reasons), refusal.text, now()),
        )
        found = (_proposal(conn, refusal, reason, job) for reason in refusal.reasons)
        proposals = [p for found_one in found if found_one and (p := _propose(conn, *found_one, refusal))]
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


def _expect(row: sqlite3.Row, status: str) -> None:
    rule_id = row["id"]
    if row["status"] == status:
        return
    if row["status"] == "proposed":
        raise SettingError(t("learned.not_applied", "learned item {rule_id} is not applied", rule_id=rule_id))
    if row["status"] == "active":
        raise SettingError(t("learned.applied", "learned item {rule_id} is already applied", rule_id=rule_id))
    raise SettingError(t("learned.reverted", "learned item {rule_id} is already reverted", rule_id=rule_id))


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
    if row["change_id"] is not None:
        change = conn.execute("SELECT * FROM preference_changes WHERE id = ?", (row["change_id"],)).fetchone()
        old, new = (
            None if change[key] is None else json.loads(change[key]) for key in ("old_value", "new_value")
        )
        report["diff"] = {"field": change["field"], "before": old, "after": new}
    if row["status"] == "active":
        report["undo"] = t("learned.undo", "revert_learning {id}", id=row["id"])
    return report


def _entries(row: sqlite3.Row) -> list[lists.ListChange]:
    """The list entries a list_entry or migration item adds."""
    payload = json.loads(row["payload"])
    return [lists.ListChange.model_validate(entry) for entry in payload.get("entries", [payload])]


def _apply(store: Store, row: sqlite3.Row) -> int | None:
    """The change a proposal makes, in the caller's transaction: the settings change id, if it made one."""
    if row["kind"] == "list_entry":
        for entry in _entries(row):
            lists.apply_list_change(store.conn, entry, "learned")
        return None
    payload = json.loads(row["payload"])
    if current(store.conn, split_key(payload["setting"])[1]) != payload["was"]:
        message = "{setting} has changed since this was proposed: give the feedback again for a new proposal"
        raise SettingError(t("learned.stale", message, setting=payload["setting"]))
    evidence = [f"job {job_id}" for job_id in json.loads(row["evidence"])["job_ids"]]
    return apply_setting(store, payload["setting"], payload["value"], "learned", evidence).change_id


def confirm_learning(store: Store, rule_id: int) -> dict[str, Any]:
    """Apply one proposal as a learned change; the report carries its one-step undo. The change and the
    rule's new status commit together."""
    row = _rule(store.conn, rule_id)
    _expect(row, "proposed")
    with store.conn, using(layers_for(store.conn, None)):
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


def _revert(store: Store, row: sqlite3.Row) -> None:
    """Undo one applied item in the caller's transaction: a setting as the logged change it made, list
    entries each by itself through the list write, unless you have since replaced it with your own."""
    _expect(row, "active")
    if row["kind"] == "setting":
        apply_undo(store, row["change_id"])
    else:
        for entry in _entries(row):
            found = lists.find_entry(store.conn, entry)
            if found and found["source"] != "user":
                lists.apply_list_change(store.conn, entry.model_copy(update={"action": "remove"}), "learned")
    store.conn.execute("UPDATE learned_rules SET status = 'reverted' WHERE id = ?", (row["id"],))


def revert_learning(store: Store, target: int | Literal["all"]) -> list[dict[str, Any]]:
    """Undo one applied item, or every applied item, latest change first. All or nothing."""
    ids = (
        [
            row["id"]
            for row in store.conn.execute(
                "SELECT r.id FROM learned_rules r LEFT JOIN preference_changes c ON c.id = r.change_id "
                "WHERE r.status = 'active' AND coalesce(c.undone, 0) = 0 ORDER BY r.change_id DESC, r.id DESC"
            )
        ]
        if target == "all"
        else [target]
    )
    with store.conn:
        for rule_id in ids:
            _revert(store, _rule(store.conn, rule_id))
    return [_report(store.conn, _rule(store.conn, rule_id)) for rule_id in ids]
