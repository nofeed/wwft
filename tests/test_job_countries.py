"""One title advertised in several countries is one job per country, however its ads arrive."""

import time
from itertools import permutations

import pytest
from support.stored import candidates, context, store_job

from wwft import applications, db
from wwft.applications import TrackApplication
from wwft.employers import employer_stage
from wwft.jobs import absorb, job_country, load_jobs, place_key, refresh_job, settled_country
from wwft.lists import apply_lists
from wwft.packs import load_packs
from wwft.packs.localities import Gazetteer
from wwft.pipeline import Candidate
from wwft.sources.lever import location_of

ITALY = Gazetteer(load_packs(["it"]))


def _ad(store, number, location, source="greenhouse", title="Backend Engineer", **fields):
    fields = {"company": "Acme"} | fields
    return store_job(store, source, source_id=str(number), title=title, location=location,
                     url=f"https://x.example/{number}", **fields)  # fmt: skip


async def _searched(store, *ids):
    ctx = context(store, ids)
    return await apply_lists(await employer_stage(candidates(store, *ids), ctx), ctx)


def _hidden(found):
    return [[reason.code for reason in c.set_aside] for c in found]


@pytest.mark.parametrize(
    ("location", "country", "expected"),
    [
        ("Remote, Italy", None, "remote@IT"),
        ("Remote (Italia)", None, "remote@IT"),
        ("Remote, Spain", "IT", "remote@ES"),
        ("Da remoto (EMEA)", None, "da remoto@emea"),
        ("Remote, Europe", "IT", "remote@IT"),
        ("Remote", None, "remote"),
        ("Remote", "Worldwide", "remote"),
        ("Remote job", "Germany", "remote job@DE"),
        ("Remote CA", "US", "remote ca"),
        ("Remote - Italy", None, "remote italy@IT"),
        ("Europe", "ES", "europe@ES"),
        ("Remote (DE)", None, "remote@de"),
        ("Remote, Canada", None, "remote@CA"),
        (None, "it", "@IT"),
        (None, None, ""),
        ("Milano, Italy", "IT", "milano"),
        ("Milano (MI)", None, "milano"),
        ("Madrid, Spain", "ES", "madrid"),
        ("Italy, Remote", "IT", "italy@IT"),
    ],
)
def test_only_remote_wording_takes_a_country_into_the_key(location, country, expected):
    assert place_key({"location": location, "country": country}, ITALY) == expected


@pytest.mark.parametrize(
    ("location", "country", "expected"),
    [
        ("Remote (Spain)", None, "ES"),
        ("Naples, Italy", "it", "IT"),
        ("Madrid", "Spain", "ES"),
        ("Remote", "UK", "GB"),
        ("Remote, Texas", None, "US"),
        ("Remote, Italy, Spain", None, "ES IT"),
        ("Remote, Italy, Spain", "IT", "IT"),
        ("Remote, Italy, Europe", None, "IT"),
        ("Remote, Europe", "ES", "ES"),
        ("Remote, Europe", None, "europe"),
        ("Milan · Madrid, Spain", "IT", "IT"),
        ("Remote, IT", None, "it"),
        ("Remote, IT", "Italy", "IT"),
        ("Remote - Italy", None, "IT"),
        ("(Remote) Italy", None, "IT"),
        ("Remote, US only", None, "US"),
        ("Remote, Italy and Spain", None, "ES IT"),
        ("Remote, Europe (no UK)", None, "GB europe no"),
        ("Da remoto (DE)", None, "de"),
        ("Da remoto", None, ""),
        ("Milano (MI)", None, ""),
        ("WFH", None, ""),
        ("Remote, Europe or USA", None, "US europe"),
        ("Remote, Europe or USA", "IT", "IT"),
        ("Quartu Sant'Elena (CA)", None, ""),
        ("Perosa Argentina, Italia", None, "IT"),
        ("Palau", None, ""),
        ("Monaco di Baviera", "DE", "DE"),
        ("Milano (Remote, Europe)", None, ""),
        ("Remote", "ITA", ""),
        ("Remote", None, ""),
    ],
)
def test_a_country_has_one_code_however_it_is_stated(location, country, expected):
    assert settled_country({"location": location, "country": country}, ITALY) == expected


ADS = [("Remote, Italy", None), ("Remote", "ES"), ("Remote", None)]


@pytest.mark.parametrize("order", list(permutations(range(len(ADS)))))
async def test_ads_of_different_countries_never_share_a_job(ready, order):
    ids = [_ad(ready, n, ADS[n][0], country=ADS[n][1]) for n in order]
    assert len(set(ids)) == 3
    assert _hidden(await _searched(ready, *ids)) == [[]] * 3  # "Remote" could be either: it stays too


@pytest.mark.parametrize(
    "other",
    [
        ("Remote, Spain", None),
        ("Remote, Europe", None),
        ("Remote, Texas", None),
        ("Remote, Italy, Spain", None),
    ],
)
async def test_close_titles_in_two_countries_are_both_shown(ready, other):
    italy = _ad(ready, 1, "Remote, Italy", title="Senior Backend Engineer")
    elsewhere = _ad(ready, 2, other[0], country=other[1])
    assert _hidden(await _searched(ready, italy, elsewhere)) == [[], []]


@pytest.mark.parametrize("location", ["Remote, Europe", "Remote, Italy, Spain"])
def test_one_wide_location_listed_under_two_countries_is_two_jobs(ready, location):
    assert _ad(ready, 1, location, country="IT") != _ad(ready, 2, location, country="ES")


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ({"hiring_region": "USA"}, {"hiring_region": "Italy"}),
        ({"hiring_region": "Europe"}, {"hiring_region": "Italy"}),
        ({"hiring_region": "USA"}, {"hiring_region": "USA or Europe"}),
        ({"location": "WFH", "hiring_region": "Italy"}, {"location": "WFH", "hiring_region": "Spain"}),
        ({"location": "Remote (DE)"}, {"location": "Remote (ES)"}),
        ({"location": "Remote, IT"}, {"location": "Remote, Spain"}),
        ({"location": "Da remoto (Milano)"}, {"location": "Da remoto (Roma)"}),
        ({"location": "Remote - Italy"}, {"location": "Remote - Spain"}),
        ({"location": "EMEA", "country": "IT"}, {"location": "EMEA", "country": "ES"}),
        ({"location": "WFH", "country": "IT"}, {"location": "WFH", "country": "ES"}),
        ({"location": "Homeoffice", "country": "IT"}, {"location": "Homeoffice", "country": "ES"}),
    ],
)
@pytest.mark.parametrize("title", ["Backend Engineer", "Senior Backend Engineer"])
async def test_remote_ads_that_may_be_for_different_countries_are_both_shown(ready, one, other, title):
    ads = [{"location": None, "remote": "remote"} | fields for fields in (one, other)]
    ids = [_ad(ready, 1, **ads[0]), _ad(ready, 2, title=title, **ads[1])]
    assert len(set(ids)) == 2
    assert _hidden(await _searched(ready, *ids)) == [[], []]


@pytest.mark.parametrize("locations", [("Remote", "Remote, Italy"), ("Remote, Italy", "Remote")])
async def test_an_ad_with_no_country_duplicates_the_only_one_it_can_be(ready, locations):
    ids = [_ad(ready, n, location) for n, location in enumerate(locations)]
    assert len(set(ids)) == 2
    assert _hidden(await _searched(ready, *ids)) == [[], ["job.duplicate"]]


async def test_ads_with_no_country_duplicate_each_other_beside_two_countries(ready):
    ids = [_ad(ready, 1, "Remote, Italy"), _ad(ready, 2, "Remote, Spain"), _ad(ready, 3, "Remote")]
    ids.append(_ad(ready, 4, "Remote", title="Senior Backend Engineer"))
    assert _hidden(await _searched(ready, *ids)) == [[], [], [], ["job.duplicate"]]


TITLES = {"Remote, Italy": "Backend Platform Engineer", "Remote": "Backend Engineer",
          "Remote, Spain": "Backend Engineer Payments"}  # fmt: skip


@pytest.mark.parametrize("order", list(permutations(TITLES)))
async def test_an_ad_with_no_country_between_two_close_titles_hides_neither(ready, order):
    ids = [_ad(ready, n, where, title=TITLES[where]) for n, where in enumerate(order)]
    assert _hidden(await _searched(ready, *ids)) == [[]] * 3


async def test_a_job_already_set_aside_still_counts_as_a_country_an_ad_may_be_for(ready):
    spain = _ad(ready, 1, "Remote, Spain")
    applications.track(ready, TrackApplication(job_id=spain))
    found = await _searched(ready, _ad(ready, 2, "Remote, Italy"), spain, _ad(ready, 3, "Remote"))
    assert _hidden(found) == [[], ["job.already_applied"], []]


def test_the_same_place_from_two_sources_is_one_job(ready):
    assert _ad(ready, 1, "Remote, Italy") == _ad(ready, 1, "Remote (Italy)", source="arbeitnow")
    assert _ad(ready, 3, "Palau (SS)") == _ad(ready, 3, "Palau, Italia", source="arbeitnow")
    assert _ad(ready, 2, "Milano, Italy") == _ad(ready, 2, "Milano (MI)", source="arbeitnow")


@pytest.mark.parametrize(
    ("listed", "ads", "left"),
    [
        ([("Remote", "ES")], [("Remote", "IT")], 2),
        ([("Remote", "IT")], [("Remote", "IT")], 1),
        ([("Remote", None)], [("Remote", "IT"), ("Remote", "ES")], 3),
        ([("Remote", None)], [("Remote", "IT"), ("Remote, Spain", None)], 3),
        ([("Remote", "IT"), ("Remote", "ES")], [("Remote", None)], 3),
        ([(None, "ES")], [(None, "IT")], 2),
        ([(None, "ES"), (None, "IT")], [("Milano", None)], 3),
        ([(None, "IT"), ("Madrid", "ES")], [("Milano", None)], 2),
        ([("Milano", "IT")], [("Milano, Lombardia", None), (None, "DE")], 2),
    ],
)
async def test_an_ad_joins_a_board_job_only_in_its_country(ready, listed, ads, left):
    ids = [_ad(ready, n, where, "greenhouse", country=code, company="Acme S.r.l.")
           for n, (where, code) in enumerate(listed)]  # fmt: skip
    ids += [_ad(ready, n, where, "remotive", country=code)
            for n, (where, code) in enumerate(ads, len(listed))]  # fmt: skip
    found = await employer_stage(candidates(ready, *ids), context(ready, ids))
    assert len(found) == left
    assert all(len(job_country(c.job, ITALY).split()) <= 1 for c in found)


@pytest.mark.parametrize(("region", "left"), [("Italy", 1), ("USA", 2), ("Worldwide", 2)])
async def test_a_hiring_region_is_the_country_of_an_ad_with_no_location(ready, region, left):
    board = _ad(ready, 1, "Remote, Italy", company="Acme S.r.l.")
    ad = _ad(ready, 2, None, "remotive", remote="remote", hiring_region=region)
    assert len(await employer_stage(candidates(ready, board, ad), context(ready, [board, ad]))) == left


async def test_one_title_in_many_towns_is_traced_quickly(ready):
    board = _ad(ready, 1, "Remote", source="greenhouse", company="Acme S.r.l.")
    (ad,) = candidates(ready, _ad(ready, 2, "Milano, Italia", "remotive"))
    found = candidates(ready, board)
    for town in load_packs(["it"])[0].municipalities[:600]:
        listing = {**ad.job["listings"][0], "fields": {"location": town.name}}
        found.append(Candidate(ad.job | {"location": town.name, "listings": [listing]}))
    start = time.process_time()
    assert len(await employer_stage(found, context(ready, [board]))) == 601
    assert time.process_time() - start < 3


async def test_an_application_never_hides_the_same_town_name_abroad(ready):
    applied = _ad(ready, 1, "Verona, Italy")
    applications.track(ready, TrackApplication(job_id=applied))
    abroad = _ad(ready, 2, "Verona", country="US", title="Senior Backend Engineer")
    (found,) = await _searched(ready, abroad)
    assert (found.set_aside, [flag.code for flag in found.flags]) == ([], ["job.applied_same_role_elsewhere"])


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Remote, Italy", "Remote, Italy, Spain"),
        ("Remote, Europe", "Remote, Italy"),
        ("Remote", "Remote, Spain"),
    ],
)
async def test_the_ad_applied_to_stays_applied_when_its_countries_change(ready, before, after):
    applied = _ad(ready, 1, before)
    applications.track(ready, TrackApplication(job_id=applied))
    moved = _ad(ready, 1, after)
    applications.track(ready, TrackApplication(job_id=applied, status="screening"))
    other = _ad(ready, 2, "Remote, Germany")
    found = await _searched(ready, moved, other)
    assert _hidden(found) == [["job.already_applied"], []]
    assert [flag.code for flag in found[1].flags] == ["job.applied_same_role_elsewhere"]


async def test_a_status_update_does_not_forget_the_ad_applied_to(ready):
    applied = _ad(ready, 1, "Remote, Italy")
    assert _ad(ready, 2, "Remote, Italy", "arbeitnow") == applied
    applications.track(ready, TrackApplication(job_id=applied))
    moved = _ad(ready, 1, "Remote, Italy, Spain")
    applications.track(ready, TrackApplication(job_id=applied, status="screening"))
    assert _hidden(await _searched(ready, moved)) == [["job.already_applied"]]


async def test_an_application_is_for_the_country_its_job_has_now(ready):
    applied = _ad(ready, 1, "Remote, Italy", "remotive")
    spain = _ad(ready, 2, "Remote, Spain")
    with ready.conn:
        absorb(ready.conn, applied, spain)
        refresh_job(ready.conn, applied)
    application = applications.track(ready, TrackApplication(job_id=applied))
    assert application["location"] == "Remote, Spain"  # the board's, while one job held both
    (found,) = await _searched(ready, _ad(ready, 2, "Remote, Spain"))
    assert (found.set_aside, [flag.code for flag in found.flags]) == ([], ["job.applied_same_role_elsewhere"])


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_a_job_that_loses_an_ad_keeps_only_what_the_others_state(ready, order):
    def fetch(number, location):
        title = ("BACKEND ENGINEER", "Backend Engineer")[number - 1]
        return _ad(ready, number, location, title=title, updated_at=f"2026-12-1{9 - number}")

    job_id = fetch(1, "Remote, Italy")
    assert fetch(2, "Remote, Italy") == job_id
    for number in order:
        fetch(number, ("Remote, Spain", "Remote, Italy")[number - 1])
    (kept,) = load_jobs(ready.conn, {job_id})
    assert (kept["title"], kept["updated_at"]) == ("Backend Engineer", "2026-12-17")


MERGED = {
    "locations": {1: ("Remote, Italy", None), 2: ("Remote, Spain", None)},
    "source fields": {1: ("Remote", "IT"), 2: ("Remote", "ES")},
}


def _fetched(store, number, ads):
    where, country = ads[number]
    pay, day = 40000 + number, f"2026-12-1{number}"
    return _ad(store, number, where, source="lever", country=country, salary_min=pay, currency="EUR",
               description="" if number == 1 else "in Spain", posted_at=day,
               raw={"categories": {"location": where}})  # fmt: skip


def _merged_by_0_1_1(store, ads):
    """One job holding an Italian and a Spanish ad, as 0.1.1 stored them, with an application on it."""
    italy, spain = _fetched(store, 1, ads), _fetched(store, 2, ads)
    with store.conn:
        absorb(store.conn, italy, spain)
        store.conn.execute("UPDATE jobs SET dedupe_key = 'acme|backend engineer|remote'")
        refresh_job(store.conn, italy)
    applications.track(store, TrackApplication(job_id=italy))
    return italy


def _upgrade(store):
    with store.conn:
        dict(db.migrations())[456](store.conn)
    return [tuple(row) for row in store.conn.execute("SELECT id, dedupe_key FROM jobs ORDER BY id")]


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
@pytest.mark.parametrize("ads", MERGED.values(), ids=MERGED)
async def test_a_wrongly_merged_job_splits_at_the_next_fetch(ready, ads, order):
    kept = _merged_by_0_1_1(ready, ads)
    assert _upgrade(ready) == [(kept, "acme|backend engineer|remote@IT")]
    with ready.conn:
        ready.conn.execute("INSERT INTO job_vectors VALUES (?, 'm', x'00')", (kept,))
    ids = {n: _fetched(ready, n, ads) for n in order}
    assert not ready.conn.execute("SELECT * FROM job_vectors").fetchall()  # made from both ads' text
    assert ids[1] == kept != ids[2]
    found = {job["id"]: job for job in load_jobs(ready.conn, set(ids.values()))}
    for n, text in ((1, ""), (2, "in Spain")):
        job = found[ids[n]]
        assert (job["location"], job["country"], job["description"]) == (*ads[n], text)
        assert (job["salary_min"], job["posted_at"], len(job["listings"])) == (40000 + n, f"2026-12-1{n}", 1)
    assert [row["job_id"] for row in ready.conn.execute("SELECT job_id FROM applications")] == [kept]
    italy, spain = await _searched(ready, ids[1], ids[2])
    assert _hidden([italy, spain]) == [["job.already_applied"], []]
    assert [flag.code for flag in spain.flags] == ["job.applied_same_role_elsewhere"]


@pytest.mark.parametrize(
    ("location", "stored"), [("Remote, Italy", "remote"), (None, ""), ("Remote · Italy", "remote · italy")]
)
def test_a_remote_lever_job_with_several_locations_keeps_its_id(ready, location, stored):
    raw = {"workplaceType": "remote", "categories": {"location": location,
           "allLocations": ["Remote, Italy", "Remote, Spain"]}}  # fmt: skip
    old = _ad(ready, 1, location, source="lever", raw=raw)
    with ready.conn:
        ready.conn.execute("UPDATE jobs SET dedupe_key = 'acme|backend engineer|' || ?", (stored,))
    assert _upgrade(ready) == [(old, "acme|backend engineer|remote@ES IT")]
    assert _ad(ready, 1, location_of(raw), source="lever", raw=raw) == old


def test_the_migration_never_merges_and_leaves_other_jobs_alone(ready):
    italy = _ad(ready, 1, "Remote, Italy")
    spain = _ad(ready, 2, "Remote", country="ES")
    for n, where in enumerate(("Remote", "Milano, Italy", "Madrid, Spain"), 3):
        _ad(ready, n, where, title="Dev")
    before = [tuple(row) for row in ready.conn.execute("SELECT id, dedupe_key FROM jobs ORDER BY id")]
    assert _upgrade(ready) == before
    with ready.conn:  # the key Italy's job would take is another job's
        for place, job_id in (("remote", italy), ("remote@IT", spain)):
            ready.conn.execute(
                "UPDATE jobs SET dedupe_key = 'acme|backend engineer|' || ? WHERE id = ?", (place, job_id)
            )
    taken = [tuple(row) for row in ready.conn.execute("SELECT id, dedupe_key FROM jobs ORDER BY id")]
    assert _upgrade(ready) == taken == _upgrade(ready)


def test_a_job_whose_only_listing_moved_can_still_be_tracked(ready):
    old = _ad(ready, 1, "Remote")
    moved = _ad(ready, 1, "Remote, Italy")
    assert old != moved
    applications.track(ready, TrackApplication(job_id=old))
    row = ready.conn.execute("SELECT job_id, via, listings FROM applications").fetchone()
    assert (row["job_id"], row["via"], row["listings"]) == (old, None, "[]")
