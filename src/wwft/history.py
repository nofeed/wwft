"""P1.8: import already-applied jobs from a CSV or Markdown table, or from lines of pasted text."""

import csv
import re
from datetime import date
from typing import Any, get_args

from wwft.applications import (
    STATUSES,
    Channel,
    application_key,
    create_application,
    load_applications,
)
from wwft.claims import normalize
from wwft.companies import legal_forms
from wwft.packs import installed_packs
from wwft.packs.localities import Gazetteer
from wwft.settings import Store, active_packs

COLUMNS = {
    "company": ("company", "company name", "employer", "azienda"),
    "title": ("title", "job title", "role", "position", "job", "ruolo"),
    "applied_at": ("date", "date applied", "applied", "applied_at", "data"),
    "current_status": ("status", "stato"),
    "channel": ("channel", "canale"),
    "notes": ("notes", "note"),
    "location": ("location", "city", "citta", "sede"),
}
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
BULLET = re.compile(r"^(?:[-*+]|\d+[.)])\s+")
TITLE_AT_COMPANY = re.compile(r"^(?P<title>.+?)\s+(?:at|presso)\s+(?P<company>.+)$", re.IGNORECASE)
STRAY = re.compile(r"^[,;:|]|[,;:|]$|\|")  # punctuation a tidy company or title never has
HEADER_LINES = 5  # a table may follow a few lines of title
COMPANY_DASH_TITLE = re.compile(r"^(?P<company>.+?)(?:\s+[-–—]\s+|:\s+)(?P<title>.+)$")


def _delimiter(line: str) -> str:
    return "|" if "|" in line else max("\t;,", key=line.count)


def _cells(line: str, delimiter: str) -> list[str]:
    if delimiter == "|":
        return [cell.strip() for cell in line.strip().strip("|").split("|")]
    return next(csv.reader([line], delimiter=delimiter))


def _header(line: str, delimiter: str) -> list[str | None] | None:
    names = [normalize(cell) for cell in _cells(line, delimiter)]
    columns = [next((key for key, aliases in COLUMNS.items() if name in aliases), None) for name in names]
    return columns if {"company", "title"} <= set(columns) else None


def _entry(fields: dict[str, str] | None) -> dict[str, Any]:
    """One application's columns, or ValueError for a date, status or channel it can't read."""
    entry: dict[str, Any] = {key: value.strip() or None for key, value in (fields or {}).items()}
    if not (entry.get("company") and entry.get("title")):
        raise ValueError("company and title are needed")
    if entry.get("applied_at"):
        entry["applied_at"] = date.fromisoformat(entry["applied_at"]).isoformat()
    status = normalize(entry.get("current_status") or "applied").replace(" ", "_")
    channel = normalize(entry["channel"]).replace(" ", "_") if entry.get("channel") else None
    if status not in STATUSES or channel not in (None, *get_args(Channel)):
        raise ValueError(f"{status} {channel}")
    return entry | {"current_status": status, "channel": channel}


def _separator(row: dict[str, str]) -> bool:
    return all(set(cell) <= set("-: ") for cell in row.values())  # | --- | --- |


def _text_row(line: str) -> dict[str, str] | None:
    """Company and title from one line; None when it fits no single pattern, or leaves stray punctuation."""
    line = BULLET.sub("", line)
    found = ISO_DATE.search(line)
    line = (line.replace(found.group(), "") if found else line).replace("()", "").strip(" -–—")
    matches = [m for m in (TITLE_AT_COMPANY.match(line), COMPANY_DASH_TITLE.match(line)) if m]
    if len(matches) != 1 or any(STRAY.search(part) for part in matches[0].groupdict().values()):
        return None
    return matches[0].groupdict() | ({"applied_at": found.group()} if found else {})


def _table_rows(
    raw: list[str], index: int, delimiter: str, columns: list[str | None]
) -> list[tuple[str, dict[str, str] | None]]:
    if delimiter == "|":
        lines = [line for line in raw[index + 1 :] if line.strip()]
        cells = [(line, _cells(line, delimiter)) for line in lines]
    else:  # csv.reader reads quoted cells that span lines
        cells = [
            (delimiter.join(row), row) for row in csv.reader(raw[index + 1 :], delimiter=delimiter) if row
        ]
    rows = [
        (line, {key: cell for key, cell in zip(columns, row, strict=False) if key}) for line, row in cells
    ]
    return [(line, row) for line, row in rows if not _separator(row)]


def _rows(content: str) -> list[tuple[str, dict[str, str] | None]]:
    raw = content.lstrip("\ufeff").splitlines(keepends=True)
    blocks = [(index, line) for index, line in enumerate(raw) if line.strip()]
    for index, line in blocks[:HEADER_LINES]:
        delimiter = _delimiter(line)
        if not line.startswith("#") and (columns := _header(line, delimiter)):
            return _table_rows(raw, index, delimiter, columns)
    return [(line.strip(), _text_row(line.strip())) for _, line in blocks]


def parse_history(content: str) -> tuple[list[dict[str, Any]], list[str]]:
    """The applications written in `content`, and the lines that could not be read."""
    entries, unreadable = [], []
    for line, row in _rows(content):
        try:
            entries.append(_entry(row))
        except ValueError:
            unreadable.append(line)
    return entries, unreadable


def import_history(store: Store, content: str) -> dict[str, Any]:
    """Fill applications from `content`; one already there (same company and title, and city when the row
    names one) is skipped."""
    entries, unreadable = parse_history(content)
    forms, places = legal_forms(active_packs(store.conn)), Gazetteer(installed_packs())
    known = {application_key(app, forms, places) for app in load_applications(store.conn)}
    roles = {key[:2] for key in known}
    added = 0
    with store.conn:
        for entry in entries:
            key = application_key({"location": None} | entry, forms, places)
            if key not in known if key[2] else key[:2] not in roles:
                known.add(key)
                roles.add(key[:2])
                create_application(store.conn, {"applied_at": None} | entry, None)
                added += 1
    return {"imported": added, "skipped": len(entries) - added, "unreadable": unreadable}
