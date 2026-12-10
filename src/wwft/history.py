"""P1.8: import already-applied jobs from a CSV or Markdown table, or from lines of pasted text."""

import csv
import re
from datetime import date
from typing import Any

from wwft.applications import STATUSES, create_application, find_application
from wwft.claims import normalize
from wwft.settings import Store

COLUMNS = {
    "company": ("company", "employer", "azienda"),
    "title": ("title", "role", "position", "job", "ruolo"),
    "applied_at": ("date", "applied", "applied_at", "data"),
    "current_status": ("status", "stato"),
    "channel": ("channel", "canale"),
    "notes": ("notes", "note"),
}
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
BULLET = re.compile(r"^(?:[-*+]|\d+[.)])\s+")
TITLE_AT_COMPANY = re.compile(r"^(?P<title>.+?)\s+(?:at|presso)\s+(?P<company>.+)$", re.IGNORECASE)
COMPANY_DASH_TITLE = re.compile(r"^(?P<company>.+?)\s+[-–—:]\s+(?P<title>.+)$")


def _cells(line: str) -> list[str]:
    if "|" in line:
        return [cell.strip() for cell in line.strip().strip("|").split("|")]
    return next(csv.reader([line], delimiter="\t" if "\t" in line else ","))


def _header(line: str) -> list[str | None] | None:
    names = [normalize(cell) for cell in _cells(line)]
    columns = [next((key for key, aliases in COLUMNS.items() if name in aliases), None) for name in names]
    return columns if {"company", "title"} <= set(columns) else None


def _entry(fields: dict[str, str] | None) -> dict[str, Any]:
    """One application's columns, or ValueError for a date or status it can't read."""
    if not fields or not (fields.get("company") and fields.get("title")):
        raise ValueError("company and title are needed")
    entry: dict[str, Any] = {key: value.strip() or None for key, value in fields.items()}
    if entry.get("applied_at"):
        entry["applied_at"] = date.fromisoformat(entry["applied_at"]).isoformat()
    status = normalize(entry.get("current_status") or "applied").replace(" ", "_")
    if status not in STATUSES:
        raise ValueError(status)
    return entry | {"current_status": status}


def _separator(row: dict[str, str]) -> bool:
    return all(set(cell) <= set("-: ") for cell in row.values())  # | --- | --- |


def _text_row(line: str) -> dict[str, str] | None:
    line = BULLET.sub("", line)
    found = ISO_DATE.search(line)
    line = (line.replace(found.group(), "") if found else line).strip(" ,;()-")
    match = TITLE_AT_COMPANY.match(line) or COMPANY_DASH_TITLE.match(line)
    if match is None:
        return None
    return match.groupdict() | ({"applied_at": found.group()} if found else {})


def _rows(lines: list[str]) -> list[tuple[str, dict[str, str] | None]]:
    columns = _header(lines[0]) if lines else None
    if columns is None:
        return [(line, _text_row(line)) for line in lines]
    rows = [
        (line, {key: cell for key, cell in zip(columns, _cells(line), strict=False) if key})
        for line in lines[1:]
    ]
    return [(line, row) for line, row in rows if not _separator(row)]


def parse_history(content: str) -> tuple[list[dict[str, Any]], list[str]]:
    """The applications written in `content`, and the lines that could not be read."""
    entries, unreadable = [], []
    for line, row in _rows([line for line in content.splitlines() if line.strip()]):
        try:
            entries.append(_entry(row))
        except ValueError:
            unreadable.append(line)
    return entries, unreadable


def import_history(store: Store, content: str) -> dict[str, Any]:
    """Fill applications from `content`; one already there (same company and title) is skipped."""
    entries, unreadable = parse_history(content)
    added = 0
    with store.conn:
        for entry in entries:
            if find_application(store.conn, None, entry.get("company"), entry["title"]) is None:
                create_application(store.conn, {"applied_at": None} | entry, None)
                added += 1
    return {"imported": added, "skipped": len(entries) - added, "unreadable": unreadable}
