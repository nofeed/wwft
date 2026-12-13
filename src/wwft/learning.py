"""R1 and G1: refusal reasons, the changes they propose, and the log of everything learned, with undo.

A proposal changes nothing. Confirming applies it: a setting through the logged settings write with source
`learned`, a list entry through the list write, owned by its item, an application status as a new event in
its history. An item is active while its change is live; reverting writes the setting's previous value back,
deletes the entries the item owns, or adds the previous status as a new event (C20: nothing is deleted).
"""

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from wwft import lists
from wwft.applications import load_applications, require_job, set_status
from wwft.db import inserted_id, now
from wwft.layers import field_key, layers_for, split_key, using
from wwft.messages import t
from wwft.settings import SettingError, Store, apply_setting, current, resolve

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
WAITING = ("applied", "screening", "interviewing")  # statuses where the employer owes an answer


def _floor_above(conn: sqlite3.Connection) -> tuple[dict[str, Any], list[int]] | None:
    """A higher floor, for the layer the floor in effect comes from, and the jobs behind it: once three jobs
    refused as too low within 90 days paid at or above the floor (same currency), just above the lowest upper
    figure, up to the next thousand."""
    layer, floor, _ = resolve(conn, "salary_floor")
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
        labels = (lists.entry_label(lists.ListChange.model_validate(entry)) for entry in payload["entries"])
        values = ", ".join(dict.fromkeys(labels))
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
    if kind == "application_status":
        message = 'set application {id} ("{title}") from {was} to {status}'
        return t(
            "learned.application_status",
            message,
            id=payload["application_id"],
            title=payload["title"],
            was=payload["was"],
            status=payload["status"],
        )
    value = json.dumps(payload["value"])
    if "highest" in payload:
        message = "set {setting} to {value} (the highest of the three refused jobs paid {highest})"
        return t(
            "learned.floor", message, setting=payload["setting"], value=value, highest=payload["highest"]
        )
    return t("learned.setting", "set {setting} to {value}", setting=payload["setting"], value=value)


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
    with conn, using(layers_for(conn, None)):
        cursor = conn.execute(
            "INSERT INTO feedback (job_id, signal, reasons, text, created_at) VALUES (?, 'refused', ?, ?, ?)",
            (refusal.job_id, json.dumps(refusal.reasons), refusal.text, now()),
        )
        found = filter(None, (_proposal(conn, refusal, reason, job) for reason in refusal.reasons))
        evidence = {"reasons": refusal.reasons, "text": refusal.text}
        proposals = [
            p
            for kind, payload, job_ids in found
            if (p := _propose(conn, kind, payload, {"job_ids": job_ids} | evidence))
        ]
    return {
        "feedback_id": inserted_id(cursor),
        "proposals": proposals,
        "next": t(
            "learned.confirm", "Nothing changed. confirm_learning <id> applies a proposal; it can be undone"
        ),
    }


def _propose_no_response(conn: sqlite3.Connection) -> None:
    """Propose "no response" for each application waiting on the employer with no update (a status change
    or a note) for applications.no_response_days."""
    days = current(conn, "applications.no_response_days")
    quiet = (date.today() - timedelta(days=days)).isoformat()
    for app in load_applications(conn):
        if app["current_status"] in WAITING and app["updated_at"] <= quiet:
            payload = {"application_id": app["id"], "title": app["title"], "was": app["current_status"]}
            evidence = {"last_update": app["updated_at"], "no_response_days": days}
            conn.execute(  # a pending proposal from before the application's last update is stale
                "DELETE FROM learned_rules WHERE kind = 'application_status' AND status = 'proposed' "
                "AND json_extract(payload, '$.application_id') = ? "
                "AND json_extract(evidence, '$.last_update') != ?",
                (app["id"], app["updated_at"]),
            )
            _propose(conn, "application_status", payload | {"status": "no_response"}, evidence)


def _rule(conn: sqlite3.Connection, rule_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM learned_rules WHERE id = ?", (rule_id,)).fetchone()
    if row is None:
        raise SettingError(t("learned.no_rule", "no learned item {rule_id}", rule_id=rule_id))
    return row  # type: ignore[no-any-return]


def _replaced(conn: sqlite3.Connection, row: sqlite3.Row, *paths: str) -> bool:
    """A newer applied item of the same kind has the same payload values at these JSON paths."""
    same = "".join(f" AND json_extract(payload, '{path}') = json_extract(?1, '{path}')" for path in paths)
    return (
        conn.execute(
            f"SELECT 1 FROM learned_rules WHERE kind = ?3 AND status = 'applied' AND id > ?2{same}",
            (row["payload"], row["id"], row["kind"]),
        ).fetchone()
        is not None
    )


def _application(conn: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    return next(app for app in load_applications(conn) if app["id"] == payload["application_id"])


def _status(conn: sqlite3.Connection, row: sqlite3.Row) -> str:
    """proposed; once applied, active while its change is live, else reverted. A setting is live while it
    holds the learned value and no newer item learned that same value; an application status, while the
    application has it and no newer item changed that application; a list item, while it owns an entry."""
    if row["status"] == "proposed":
        return "proposed"
    payload = json.loads(row["payload"])
    if row["kind"] == "setting":
        stored = conn.execute(
            "SELECT value FROM preferences WHERE field = ?", (payload["setting"],)
        ).fetchone()
        live = (
            stored is not None
            and json.loads(stored["value"] or "null") == payload["value"]
            and not _replaced(conn, row, "$.setting", "$.value")
        )
    elif row["kind"] == "application_status":
        live = _application(conn, payload)["current_status"] == payload["status"] and not _replaced(
            conn, row, "$.application_id"
        )
    else:
        live = (
            conn.execute("SELECT 1 FROM list_entries WHERE learned_id = ?", (row["id"],)).fetchone()
            is not None
        )
    return "active" if live else "reverted"


def _expect(conn: sqlite3.Connection, row: sqlite3.Row, status: str) -> None:
    rule_id, found = row["id"], _status(conn, row)
    if found == status:
        return
    if found == "proposed":
        raise SettingError(t("learned.not_applied", "learned item {rule_id} is not applied", rule_id=rule_id))
    if found == "active":
        raise SettingError(t("learned.applied", "learned item {rule_id} is already applied", rule_id=rule_id))
    raise SettingError(t("learned.reverted", "learned item {rule_id} is already reverted", rule_id=rule_id))


def _report(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    payload, status = json.loads(row["payload"]), _status(conn, row)
    report: dict[str, Any] = {
        "id": row["id"],
        "kind": row["kind"],
        "status": status,
        "what": _describe(row["kind"], payload),
        "evidence": json.loads(row["evidence"]),
        "created_at": row["created_at"],
    }
    if row["kind"] == "setting":
        report["diff"] = {"field": payload["setting"], "before": payload["was"], "after": payload["value"]}
    if status == "active":
        report["undo"] = t("learned.undo", "revert_learning {id}", id=row["id"])
    return report


def _apply(store: Store, row: sqlite3.Row) -> None:
    """The change a proposal makes, in the caller's transaction."""
    payload = json.loads(row["payload"])
    if row["kind"] == "list_entry":
        lists.apply_list_change(store.conn, lists.ListChange.model_validate(payload), "learned", row["id"])
        return
    if row["kind"] == "application_status":
        app, evidence = _application(store.conn, payload), json.loads(row["evidence"])
        if (app["current_status"], app["updated_at"]) != (payload["was"], evidence["last_update"]):
            message = "application {id} has changed since this was proposed"
            raise SettingError(t("learned.stale_application", message, id=payload["application_id"]))
        set_status(store.conn, payload["application_id"], status=payload["status"], source="learned")
        return
    if current(store.conn, split_key(payload["setting"])[1]) != payload["was"]:
        message = "{setting} has changed since this was proposed: give the feedback again for a new proposal"
        raise SettingError(t("learned.stale", message, setting=payload["setting"]))
    evidence = [f"job {job_id}" for job_id in json.loads(row["evidence"])["job_ids"]]
    apply_setting(store, payload["setting"], payload["value"], "learned", evidence)


def confirm_learning(store: Store, rule_id: int) -> dict[str, Any]:
    """Apply one proposal as a learned change; the report carries its one-step undo. The change and the
    rule's new status commit together."""
    row = _rule(store.conn, rule_id)
    _expect(store.conn, row, "proposed")
    with store.conn, using(layers_for(store.conn, None)):
        _apply(store, row)
        store.conn.execute("UPDATE learned_rules SET status = 'applied' WHERE id = ?", (rule_id,))
    return _report(store.conn, _rule(store.conn, rule_id))


def list_learned(conn: sqlite3.Connection, since: str | None, kind: str | None) -> list[dict[str, Any]]:
    """The log, after proposing "no response" for applications gone quiet."""
    with conn, using(layers_for(conn, None)):
        _propose_no_response(conn)
    rows = conn.execute(
        "SELECT * FROM learned_rules WHERE created_at >= ? AND (kind = ? OR ? IS NULL) ORDER BY id",
        (since or "", kind, kind),
    )
    return [_report(conn, row) for row in rows]


def _revert(store: Store, row: sqlite3.Row) -> None:
    """Undo one active item in the caller's transaction: a setting gets its previous value back through the
    logged write; a list item's own entries are deleted, whatever else the list holds."""
    _expect(store.conn, row, "active")
    payload = json.loads(row["payload"])
    if row["kind"] == "setting":
        apply_setting(store, payload["setting"], payload["was"], "undo")
    elif row["kind"] == "application_status":
        set_status(store.conn, payload["application_id"], status=payload["was"], source="undo")
    else:
        store.conn.execute("DELETE FROM list_entries WHERE learned_id = ?", (row["id"],))


def _active_ids(conn: sqlite3.Connection) -> list[int]:
    rows = conn.execute("SELECT * FROM learned_rules ORDER BY id DESC").fetchall()
    return [row["id"] for row in rows if _status(conn, row) == "active"]


def revert_learning(store: Store, target: int | Literal["all"]) -> list[dict[str, Any]]:
    """Undo one active item, or every active one, newest first (an older item a newer one replaced comes
    back into force and is undone in turn). All or nothing."""
    conn = store.conn
    with conn:
        if target != "all":
            _revert(store, _rule(conn, target))
            ids = [target]
        else:
            ids = []
            while todo := [rule_id for rule_id in _active_ids(conn) if rule_id not in ids]:
                _revert(store, _rule(conn, todo[0]))
                ids.append(todo[0])
    return [_report(conn, _rule(conn, rule_id)) for rule_id in ids]
