"""Dedupe keys of remote jobs with the country their first listing states: each would else get a new id at
the next fetch, away from its applications and feedback. Jobs never merge: one whose new key is taken keeps
its own. Remote Lever jobs first get every location they list, as a fetch now stores them.
Running it again changes nothing.
"""

import re
import sqlite3

from wwft.claims import normalize
from wwft.companies import legal_forms
from wwft.jobs import city, first_listing, gender_forms, listing_key, place_key, restate
from wwft.packs import PackError, installed_packs, load_packs
from wwft.packs.localities import Gazetteer
from wwft.settings import current
from wwft.sources.lever import location_of


def migrate(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT id, dedupe_key, title, company FROM jobs WHERE company != ''").fetchall()
    located = {row["id"]: first_listing(conn, row["id"]).get("location") for row in rows}
    restate(conn, "lever", "location", location_of)
    try:
        packs = installed_packs()
        legal = legal_forms(load_packs(current(conn, "markets") or []))
    except PackError:  # a broken plugin pack: keys stay as they are
        return
    forms, places = gender_forms(packs), Gazetteer(packs)
    for row in rows:
        title, company = row["title"], row["company"]
        # 0.1.1 did not end a city at "·".
        location = located[row["id"]] or ""
        cities = {city(location), normalize(re.split(r"[,(/]", location)[0])}
        if row["dedupe_key"] in {listing_key(company, title, place, legal, forms) for place in cities}:
            key = listing_key(company, title, place_key(first_listing(conn, row["id"]), places), legal, forms)
            conn.execute("UPDATE OR IGNORE jobs SET dedupe_key = ? WHERE id = ?", (key, row["id"]))
