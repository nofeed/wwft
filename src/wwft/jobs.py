"""The local job store: one row per real job, every source listing that maps to it, and fetch times."""

import json
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from datetime import date
from itertools import pairwise
from typing import Any, NamedTuple

from wwft.claims import LINE_BREAK_HYPHEN, normalize, phrase_pattern
from wwft.companies import normalize_company
from wwft.db import inserted_id
from wwft.eligibility import core_places, country_stated, split_zone
from wwft.extraction.vocabulary import (
    SENTENCE_END,
    any_of,
    any_spelling,
    negator_before,
    vocabulary,
    words_between,
)
from wwft.messages import Message, t
from wwft.packs import MarketPack, WorkModePhrases
from wwft.packs.localities import Gazetteer
from wwft.sources import Job, RawJob, SourceInfo, WorkMode, source_name

_SPLIT = re.compile(r"[,(/·]")
# Each listing's own values; the job's are recomputed from them on every save, PAY all from one listing.
MERGED = ("location", "country", "remote", "hiring_region", "stated_zone", "employment_type", "description")
PAY = ("salary_min", "salary_max", "currency", "pay_period")
CONFLICTS = ("remote", "salary_min", "salary_max", "currency", "employment_type")
EMPTY = (None, "", "unknown")
_NEAR = 5  # a share counts this many words either side of a remote word
_UNDER_100_PERCENT = r"(?<![\d.,])\d{1,2}(?:[.,]\d+)?\s*%"

type Span = tuple[int, int, str]


def phrase_work_mode(title: str, description: str, phrases: WorkModePhrases) -> tuple[WorkMode, list[str]]:
    """The work mode explicit wording states, and every phrase matched.

    A remote word ("smart working", "da remoto") is hybrid when a share sits a few words from it in its
    sentence ("2 giorni", "3 su 5", "parziale", "50%"), else remote; after a negation it says nothing.
    Hybrid wins over remote ("ibrida: 2 giorni da remoto"), unless the hybrid words sit inside a remote
    phrase ("5 giorni su 5" is remote). A sentence offering home, office or hybrid work as a choice is remote.
    """
    # A phrase across a line break ("smart\nworking") stays one sentence; every other line break ends one.
    wrapped = re.compile(
        any_spelling(phrases.remote + phrases.hybrid + phrases.partial_remote + phrases.day_words), re.I
    )
    text = LINE_BREAK_HYPHEN.sub(r"\1\2", f"{title}\n{description}")
    text = wrapped.sub(lambda m: " ".join(m.group().split()), text)
    found = [_sentence_modes(normalize(sentence), phrases) for sentence in SENTENCE_END.split(text)]
    evidence = [phrase for remote, hybrid in found for _, _, phrase in sorted(remote + hybrid)]
    mode: WorkMode = (
        "hybrid" if any(h for _, h in found) else "remote" if any(r for r, _ in found) else "unknown"
    )
    return mode, list(dict.fromkeys(evidence)) if mode != "unknown" else []


def _spans(haystack: str, phrases: list[str]) -> list[Span]:
    return [
        (m.start(), m.end(), phrase) for phrase in phrases for m in phrase_pattern(phrase).finditer(haystack)
    ]


def _shares(phrases: WorkModePhrases) -> re.Pattern[str]:
    """A day count ("2/3 gg", "alcuni giorni"), a count of days out of the week ("3 su 5"), a partial word,
    or a percentage under 100."""
    count = rf"(?:\d+(?:\s*/\s*\d+)?|{any_of(map(normalize, phrases.count_words))})"
    days, out_of = any_of(map(normalize, phrases.day_words)), any_of(map(normalize, phrases.out_of))
    partial = any_of(map(normalize, phrases.share_words))
    return re.compile(
        rf"(?<!\w)(?:{count}\s*(?:{days})|{count}\s+(?:{out_of})|{partial})(?!\w)|{_UNDER_100_PERCENT}"
    )


def _said(haystack: str, phrases: list[str]) -> list[Span]:
    return [s for s in _spans(haystack, phrases) if not negator_before(haystack, s[0])]


def _choice(haystack: str, said: list[Span], shares: list[Span], phrases: WorkModePhrases) -> list[Span]:
    """The home or remote option of a choice the sentence lists: an unnegated home or remote option, an office
    one and a hybrid one that does not lead, the last joined by an "or" word ("da casa, in ufficio o ibrido"),
    with no share inside the list or near its hybrid option."""
    words = vocabulary()
    alternatives = any_of(map(normalize, words.contract.alternatives))
    options = sorted(
        [(span, "home") for span in said + _said(haystack, words.home)]
        + [(span, "office") for span in _spans(haystack, words.office)]
        + [(span, "hybrid") for span in _spans(haystack, phrases.hybrid)]
    )
    for trio in zip(options, options[1:], options[2:], strict=False):
        spans = [span for span, _ in trio]
        listed = all(
            re.match(rf"\s*(?:,|(?:{alternatives})(?!\w))", haystack[one[1] : other[0]])
            and _near(haystack, one, other)
            for one, other in pairwise(spans)
        )
        joined = re.search(rf"(?<!\w)(?:{alternatives})(?!\w)", haystack[spans[1][1] : spans[2][0]])
        kinds = [kind for _, kind in trio]
        if set(kinds) != {"home", "office", "hybrid"} or kinds[0] == "hybrid" or not (listed and joined):
            continue
        hybrid = spans[kinds.index("hybrid")]
        if not any(
            spans[0][0] <= share[0] < spans[2][1] or _near(haystack, share, hybrid) for share in shares
        ):
            return [spans[kinds.index("home")]]
    return []


def _sentence_modes(haystack: str, phrases: WorkModePhrases) -> tuple[list[Span], list[Span]]:
    """The remote and the hybrid wording one sentence states; a choice of all three modes is remote."""
    said = _said(haystack, phrases.remote + phrases.partial_remote)
    shares = [(m.start(), m.end(), m.group()) for m in _shares(phrases).finditer(haystack)]
    if chosen := _choice(haystack, said, shares, phrases):
        return said + chosen, []
    partial = [s for s in said if s[2] in phrases.partial_remote]
    hybrid = _spans(haystack, phrases.hybrid) + [
        share for share in shares if any(_near(haystack, share, word) for word in partial)
    ]
    return said, [h for h in hybrid if not any(r[0] <= h[0] and h[1] <= r[1] for r in said)]


def _near(haystack: str, one: Span, other: Span) -> bool:
    first, second = sorted((one, other))
    return words_between(haystack, first[1], second[0]) <= _NEAR


def tag_work_mode(job: Job, phrases: WorkModePhrases) -> Job:
    """Hybrid or remote from explicit wording when the source gave no work mode."""
    if job.remote != "unknown":
        return job
    mode, evidence = phrase_work_mode(job.title, job.description, phrases)
    return job.model_copy(update={"remote": mode, "remote_evidence": evidence or None})


def with_stated_zone(job: Job) -> Job:
    """A time zone in the stated region ("Europe, CET") moves to stated_zone: it never restricts."""
    region, zone = split_zone(job.hiring_region)
    return job.model_copy(update={"hiring_region": region, "stated_zone": zone})


def retag(conn: sqlite3.Connection, phrases: WorkModePhrases) -> dict[str, int]:
    """Re-tag every stored job no listing states a work mode for; how many now are what.

    Runs inside the caller's transaction.
    """
    changed: dict[str, int] = {}
    rows = conn.execute(
        "SELECT id, title, description, remote FROM jobs "
        "WHERE remote_evidence IS NOT NULL OR remote = 'unknown'"
    ).fetchall()
    for row in rows:
        mode, evidence = phrase_work_mode(row["title"], row["description"], phrases)
        for listing in conn.execute("SELECT id, fields FROM job_sources WHERE job_id = ?", (row["id"],)):
            fields = json.loads(listing["fields"])
            if not _stated(fields, "remote"):
                fields |= {"remote": mode, "remote_evidence": evidence}
                conn.execute(
                    "UPDATE job_sources SET fields = ? WHERE id = ?", (json.dumps(fields), listing["id"])
                )
        if refresh_job(conn, row["id"])["remote"] != row["remote"]:
            changed[mode] = changed.get(mode, 0) + 1
    return changed


def gender_forms(packs: list[MarketPack]) -> re.Pattern[str]:
    """Every pack's title gender forms, whole: "Sviluppatore / a" but not "3/A" or "Data/A.I."."""
    forms = {normalize(form) for pack in packs for form in pack.title_gender_forms}
    # A form starting with "/" ends a word, so a letter comes before it.
    alternatives = "|".join(
        ("(?<=[^\\W\\d_])" if form.startswith("/") else "") + re.escape(form).replace("/", r"\s*/\s*")
        for form in forms
    )
    return re.compile(rf"\s*(?:{alternatives})(?!\w|\.\w)" if forms else "(?!)")


def normalize_title(title: str, forms: re.Pattern[str]) -> str:
    return normalize(forms.sub("", normalize(title)))


def listing_key(
    company: str, title: str, place: str, legal_forms: frozenset[str], title_forms: re.Pattern[str]
) -> str:
    """Company (legal form ignored), title (gender forms ignored) and place (see place_key)."""
    return "|".join((normalize_company(company, legal_forms), normalize_title(title, title_forms), place))


def dedupe_key(job: Job, legal_forms: frozenset[str], title_forms: re.Pattern[str], places: Gazetteer) -> str:
    """Exact match on listing_key; no company only matches itself."""
    if not job.company:
        return f"{job.source}:{job.source_id}"
    return listing_key(job.company, job.title, place_key(_fields(job), places), legal_forms, title_forms)


def first_listing(conn: sqlite3.Connection, job_id: int) -> dict[str, Any]:
    """The fields of the listing a job's stored key was made from."""
    row = conn.execute(
        "SELECT fields FROM job_sources WHERE job_id = ? ORDER BY id LIMIT 1", (job_id,)
    ).fetchone()
    return json.loads(row["fields"] or "{}") if row else {}


def absorb(conn: sqlite3.Connection, kept: int, other: int) -> None:
    """Move a duplicate's listings to the job kept, and drop the duplicate."""
    conn.execute("UPDATE job_sources SET job_id = ? WHERE job_id = ?", (kept, other))
    conn.execute(
        "UPDATE jobs SET "
        "posted_at = min(coalesce(jobs.posted_at, o.posted_at), coalesce(o.posted_at, jobs.posted_at)), "
        "first_seen_at = min(jobs.first_seen_at, o.first_seen_at), "
        "last_seen_at = max(jobs.last_seen_at, o.last_seen_at), "
        "description = coalesce(nullif(jobs.description, ''), o.description) "
        "FROM (SELECT * FROM jobs WHERE id = ?) AS o WHERE jobs.id = ?",
        (other, kept),
    )
    conn.execute("DELETE FROM job_vectors WHERE job_id = ?", (other,))
    conn.execute(
        "INSERT INTO jobs_fts (jobs_fts, rowid, title, company, description) "
        "SELECT 'delete', id, title, company, description FROM jobs WHERE id = ?",
        (other,),
    )
    conn.execute("DELETE FROM jobs WHERE id = ?", (other,))


def rekey(
    conn: sqlite3.Connection,
    key_of: Callable[[sqlite3.Row], str],
    merge: Callable[[sqlite3.Connection, int, int], None],
) -> int:
    """Give every job the key key_of computes; jobs that now share one merge into the oldest (by merge).

    How many merged. Runs inside the caller's transaction.
    """
    groups: dict[str, list[int]] = {}
    for row in conn.execute("SELECT * FROM jobs ORDER BY first_seen_at, id").fetchall():
        groups.setdefault(key_of(row), []).append(row["id"])
    merged = 0
    for key, (kept, *others) in groups.items():
        for other in others:
            merge(conn, kept, other)
        conn.execute("UPDATE jobs SET dedupe_key = ? WHERE id = ?", (key, kept))
        if others:
            refresh_job(conn, kept)
        merged += len(others)
    return merged


def city_name(location: str | None) -> str:
    return _SPLIT.split(location or "", maxsplit=1)[0].strip()


def city(location: str | None) -> str:
    return normalize(city_name(location))


def _wide(location: str | None, places: Gazetteer) -> bool:
    """No location, or one that starts with work-mode, country or region words ("Remote", "Europe")."""
    first = city_name(location)
    if places.locate(first):  # Palau is a town too
        return False
    return not core_places().unnamed(first) or places.names_no_place(first)


def place_key(ad: Mapping[str, Any], places: Gazetteer) -> str:
    """An ad's city; a wide location, or a remote ad's place no pack knows ("WFH"), also takes the country."""
    location = ad.get("location")
    unknown = ad.get("remote") == "remote" and _stated(ad, "remote") and not places.locate(location or "")
    settled = settled_country(ad, places) if unknown or _wide(location, places) else ""
    return f"{city(location)}@{settled}" if settled else city(location)


def settled_country(ad: Mapping[str, Any], places: Gazetteer) -> str:
    """The country an ad is for: the only one its location and hiring region name, else the one its source
    states, else all they name, with the words of a wide location wwft can't read; "" when there is none or
    it is a known town."""
    location, region, known = ad.get("location") or "", ad.get("hiring_region") or "", core_places()
    wide = _wide(location, places)
    # A town's own name states no country ("Perosa Argentina").
    stated_in = location if wide else location.removeprefix(city_name(location))
    text = stated_in if region in location else f"{stated_in}, {region}"
    named = {key.upper() if known.covers[key] == {key} else key for key in known.keys(text)}
    countries = [key for key in named if key.isupper()]
    # One of several places ("USA or Europe"), or one left out ("Europe, no UK"), does not speak for all.
    within = len(countries) == 1 and all(countries[0].lower() in covered for covered in known.named(text))
    if within and "·" not in location and not known.negated(text):
        return countries[0]
    stated = country_stated(ad.get("country"))
    if stated or places.locate(city_name(location)):
        return stated or ""
    parts = [part.strip(" )") for part in _SPLIT.split(text)] if wide else []
    unread = known.unnamed(", ".join(part for part in parts if not places.names_no_place(part)))
    return " ".join(sorted({*named, *unread}))


def job_country(job: dict[str, Any], places: Gazetteer) -> str:
    """The country a job's listings are for; every one of them when they differ."""
    settled = {settled_country(listing["fields"], places) for listing in job["listings"]}
    return " ".join(sorted(settled - {""}))


class Origin(NamedTuple):
    """The country a job is for, and those a job it duplicates may be for ("" is none stated)."""

    country: str
    fitting: frozenset[str]

    def fits(self, other: "Origin") -> bool:
        return self.country in other.fitting and other.country in self.fitting


def origin(country: str, alike: Iterable[str]) -> Origin:
    """A job for no stated country may be for that of the jobs alike it, when they are all for one."""
    possible = {country} if country else set(alike) - {""}
    return Origin(country, frozenset({"", *possible} if len(possible) == 1 else {""}))


def _fields(job: Job) -> dict[str, Any]:
    kept = (*MERGED, *PAY, "remote_evidence", "title", "company")
    return {name: getattr(job, name) for name in kept} | {"updated_at": _iso(job.updated_at)}


def _stated(fields: Mapping[str, Any], name: str) -> bool:
    """A value the listing states; a work mode only its wording suggests doesn't count."""
    return fields.get(name) not in EMPTY and not (name == "remote" and fields.get("remote_evidence"))


def merged_fields(listings: list[dict[str, Any]]) -> dict[str, Any]:
    """A job's fields from its listings' own, given in precedence order (the employer's ATS, then oldest).

    Each field is the first listing's that states it, pay as a whole; a worded work mode only applies when
    none states one. Listings naming the same city are one place; different places are all shown.
    """
    paid = next((f for f in listings if _stated(f, "salary_min") or _stated(f, "salary_max")), {})
    merged = {name: next((f[name] for f in listings if _stated(f, name)), None) for name in MERGED}
    merged |= {name: paid.get(name) for name in PAY}
    worded = next((f for f in listings if f.get("remote") not in EMPTY), {})
    evidence = None if merged["remote"] else worded.get("remote_evidence")
    merged["remote"] = merged["remote"] or worded.get("remote") or "unknown"
    merged["remote_evidence"] = json.dumps(evidence) if evidence else None
    places: dict[str, str] = {}
    for f in listings:
        if f.get("location"):
            places.setdefault(city(f["location"]), f["location"])
    merged["location"] = " · ".join(places.values()) or None
    disagree = [name for name in CONFLICTS if len({f[name] for f in listings if _stated(f, name)}) > 1]
    merged["disagree"] = json.dumps(disagree) if disagree else None
    return merged


def refresh_job(conn: sqlite3.Connection, job_id: int) -> dict[str, Any]:
    """Recompute a job's fields from its listings; runs inside the caller's transaction."""
    rows = conn.execute(
        "SELECT fields FROM job_sources WHERE job_id = ? ORDER BY ats DESC, first_seen_at, id", (job_id,)
    )
    old = conn.execute("SELECT description FROM jobs WHERE id = ?", (job_id,)).fetchone()["description"]
    # A listing without a description (pre-change or emptied) stands for the stored one: never blanks the job.
    listings = [json.loads(row["fields"]) for row in rows]
    listings = [f if _stated(f, "description") else f | {"description": old} for f in listings]
    merged = merged_fields(listings)
    merged["description"] = merged["description"] or old
    # An older migration runs this before later ones add their columns: write the ones there are.
    columns = {column["name"] for column in conn.execute("PRAGMA table_info(jobs)")}
    stored = {name: value for name, value in merged.items() if name in columns}
    assignments = ", ".join(f"{name} = ?" for name in stored)
    conn.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", (*stored.values(), job_id))  # noqa: S608 - column names are checked against the table
    if merged["description"] != old:
        conn.execute("DELETE FROM job_vectors WHERE job_id = ?", (job_id,))
    return merged


def _rebuild(conn: sqlite3.Connection, job_id: int) -> None:
    """Recompute a job that lost a listing from those it keeps, its name, text and dates too."""
    first = first_listing(conn, job_id)
    conn.execute(
        "UPDATE jobs SET description = '', title = coalesce(?, title), company = coalesce(?, company), "
        "(posted_at, updated_at, first_seen_at, last_seen_at) = (SELECT min(posted_at), "
        "max(json_extract(fields, '$.updated_at')), min(first_seen_at), max(last_seen_at) "
        "FROM job_sources WHERE job_id = jobs.id) WHERE id = ?",
        (first.get("title"), first.get("company"), job_id),
    )
    conn.execute("DELETE FROM job_vectors WHERE job_id = ?", (job_id,))
    refresh_job(conn, job_id)


def restate(conn: sqlite3.Connection, source: str, field: str, read: Callable[[RawJob], str | None]) -> None:
    """Read one field of a source's stored listings again from what the source sent."""
    rows = conn.execute(
        "SELECT id, job_id, raw FROM job_sources WHERE source = ? AND fields IS NOT NULL", (source,)
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE job_sources SET fields = json_set(fields, ?, ?) WHERE id = ?",
            (f"$.{field}", read(json.loads(row["raw"])), row["id"]),
        )
    for job_id in {row["job_id"] for row in rows}:
        refresh_job(conn, job_id)


def _iso(day: date | None) -> str | None:
    return day.isoformat() if day else None


def _job_id(conn: sqlite3.Connection, job: Job, key: str, seen_at: str) -> int:
    posted, updated = _iso(job.posted_at), _iso(job.updated_at)
    row = conn.execute("SELECT * FROM jobs WHERE dedupe_key = ?", (key,)).fetchone()
    if row:
        earliest = min(filter(None, (row["posted_at"], posted)), default=None)
        latest = max(filter(None, (row["updated_at"], updated)), default=None)
        conn.execute(
            "UPDATE jobs SET last_seen_at = ?, posted_at = ?, updated_at = ? WHERE id = ?",
            (seen_at, earliest, latest, row["id"]),
        )
        return int(row["id"])
    cursor = conn.execute(
        "INSERT INTO jobs (dedupe_key, title, company, remote, posted_at, updated_at, description, "
        "first_seen_at, last_seen_at) VALUES (?, ?, ?, 'unknown', ?, ?, ?, ?, ?)",
        (key, job.title, job.company, posted, updated, job.description, seen_at, seen_at),
    )
    return inserted_id(cursor)


def save_listings(
    conn: sqlite3.Connection, info: SourceInfo, keyed: list[tuple[str, Job]], scope: str, seen_at: str
) -> None:
    """Store one fetch: each listing under its dedupe key (see dedupe_key)."""
    with conn:
        for key, job in keyed:
            job_id = _job_id(conn, job, key, seen_at)
            left = conn.execute(
                "SELECT o.job_id FROM job_sources s JOIN job_sources o ON o.job_id = s.job_id "
                "WHERE o.id != s.id AND s.source = ? AND s.source_id = ? AND s.job_id != ?",
                (job.source, job.source_id, job_id),
            ).fetchone()
            conn.execute(
                "INSERT INTO job_sources (job_id, source, source_id, scope, url, posted_at, raw, fields, "
                "ats, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(source, source_id) DO UPDATE SET job_id = excluded.job_id, "
                "scope = excluded.scope, raw = excluded.raw, fields = excluded.fields, "
                "posted_at = coalesce(excluded.posted_at, posted_at), last_seen_at = excluded.last_seen_at",
                (
                    job_id,
                    job.source,
                    job.source_id,
                    scope,
                    str(job.url),
                    _iso(job.posted_at),
                    json.dumps(job.raw, ensure_ascii=False, default=str),
                    json.dumps(_fields(job), ensure_ascii=False),
                    info.ats is not None,
                    seen_at,
                    seen_at,
                ),
            )
            refresh_job(conn, job_id)
            if left:  # the job the listing moved from, when it keeps others
                _rebuild(conn, left["job_id"])


def current_job_ids(conn: sqlite3.Connection, source: str, scope: str) -> set[int]:
    """Jobs the source returned in its latest fetch for this scope."""
    rows = conn.execute(
        "SELECT DISTINCT job_id FROM job_sources WHERE source = ? AND scope = ? AND last_seen_at >= "
        "(SELECT max(at) FROM source_fetches WHERE source = ? AND scope = ? AND kind = 'fetch' "
        "AND status IN ('ok', 'partial'))",
        (source, scope, source, scope),
    )
    return {row["job_id"] for row in rows}


def matching_ids(conn: sqlite3.Connection, query: str) -> set[int]:
    words = re.findall(r"\w+", query)
    if not words:
        return set()
    expression = " ".join(f'"{word}"' for word in words)
    return {
        row[0] for row in conn.execute("SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH ?", (expression,))
    }


def load_jobs(conn: sqlite3.Connection, ids: set[int]) -> list[dict[str, Any]]:
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    jobs = {
        row["id"]: dict(row)
        for row in conn.execute(f"SELECT * FROM jobs WHERE id IN ({marks})", list(ids))  # noqa: S608 - only ? marks are added
    }
    for job in jobs.values():
        job["listings"] = []
        job["remote_evidence"] = json.loads(job["remote_evidence"] or "[]")
        job["disagree"] = json.loads(job["disagree"] or "[]")
    for row in conn.execute(
        "SELECT job_id, source, source_id, scope, url, posted_at, fields, first_seen_at, last_seen_at "  # noqa: S608 - only ? marks are added
        f"FROM job_sources WHERE job_id IN ({marks}) ORDER BY first_seen_at",
        list(ids),
    ):
        listing = dict(row)
        listing["fields"] = json.loads(listing["fields"] or "{}")
        jobs[listing.pop("job_id")]["listings"].append(listing)
    return list(jobs.values())


def short_day(day: str | None) -> str:
    """A date (or a time, on its own day) as "3 Nov"."""
    if day is None:
        return t("applied.unknown_date", "an unknown date")
    found = date.fromisoformat(day[:10])
    return f"{found.day} {found:%b}"


def _first_seen_day(job: dict[str, Any]) -> str:
    return str(job["first_seen_at"][:10])


def age_day(job: dict[str, Any]) -> str:
    """A job ages from its earliest date: stated, updated, or wwft's first sighting (spec 04)."""
    return str(min(filter(None, (job["posted_at"], job["updated_at"], _first_seen_day(job)))))


def _source_date(source: str, day: str, sources: dict[str, SourceInfo]) -> Message:
    info, name = sources.get(source), source_name(source, sources)  # not installed: the default kind
    match info.date_kind if info else SourceInfo.date_kind:
        case "posted":
            return Message.of("search.date_posted", "posted on {source} {date}", source=name, date=day)
        case "created":
            return Message.of("search.date_created", "created on {source} {date}", source=name, date=day)
        case "listed":
            return Message.of("search.date_listed", "listed on {source} {date}", source=name, date=day)


def credit(item: dict[str, Any], sources: dict[str, SourceInfo]) -> str | None:
    """What a listing's source requires next to its link, if anything."""
    info = sources.get(item["source"])
    return info.credit if info else None


def dates(job: dict[str, Any], sources: dict[str, SourceInfo]) -> list[Message]:
    """Every date of a job, labelled for what it is, earliest first."""
    found = [
        _source_date(item["source"], item["posted_at"], sources)
        for item in job["listings"]
        if item["posted_at"]
    ]
    if job["updated_at"]:
        found.append(Message.of("search.date_updated", "updated {date}", date=job["updated_at"]))
    found.append(Message.of("search.date_first_seen", "first seen by wwft {date}", date=_first_seen_day(job)))
    return list(dict.fromkeys(sorted(found, key=lambda message: dict(message.values)["date"])))
