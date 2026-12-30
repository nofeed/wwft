"""One title advertised in several countries is one job per country, however its ads arrive."""

import json
from itertools import permutations

import pytest
from support.stored import candidates, context, store_job

from wwft import applications, db
from wwft.applications import TrackApplication
from wwft.employers import employer_stage
from wwft.jobs import load_jobs, place_key, stated_country
from wwft.lists import apply_lists
from wwft.packs import load_packs
from wwft.packs.localities import Gazetteer

ITALY = Gazetteer(load_packs(["it"]))


def _ad(store, number, location, source="remotive", title="Backend Engineer", **fields):
    return store_job(store, source, source_id=str(number), title=title, company="Acme", location=location,
                     url=f"https://x.example/{number}", **fields)  # fmt: skip


async def _searched(store, *ids):
    ctx = context(store, ids)
    return await apply_lists(await employer_stage(candidates(store, *ids), ctx), ctx)


def _hidden(found):
    return [[reason.code for reason in c.set_aside] for c in found]


@pytest.mark.parametrize(
    ("location", "country", "expected"),
    [
        ("Remote, Italy", None, "remote it"),
        ("Remote (Italia)", None, "remote it"),
        ("Remote, Spain", "IT", "remote es"),
        ("Da remoto (EMEA)", None, "da remoto emea"),
        ("Remote", None, "remote"),
        ("Remote", "DE", "remote de"),
        ("Remote job", "Germany", "remote job de"),
        (None, "it", "it"),
        (None, None, ""),
        ("Milano, Italy", "IT", "milano"),
        ("Milano (MI)", None, "milano"),
        ("Madrid, Spain", "ES", "madrid"),
        ("Italy, Remote", "IT", "italy"),
    ],
)
def test_only_remote_wording_takes_a_country_into_the_key(location, country, expected):
    assert place_key(location, country, ITALY) == expected


@pytest.mark.parametrize(
    ("location", "country", "expected"),
    [
        ("Remote (Spain)", None, "ES"),
        ("Naples, Italy", "it", "IT"),
        ("Madrid", "Spain", "ES"),
        ("Remote, Italy, Spain", None, None),
        ("Milan · Madrid, Spain", "IT", "IT"),
        ("Remote, IT", None, None),
        ("Remote", None, None),
    ],
)
def test_a_country_has_one_code_however_it_is_stated(location, country, expected):
    assert stated_country(location, country) == expected


ADS = [("Remote, Italy", None), ("Remote", "ES"), ("Remote", None)]


@pytest.mark.parametrize("order", list(permutations(range(len(ADS)))))
async def test_ads_of_different_countries_never_share_a_job(ready, order):
    ids = [_ad(ready, n, ADS[n][0], country=ADS[n][1]) for n in order]
    assert len(set(ids)) == 3
    assert _hidden(await _searched(ready, *ids)) == [[]] * 3  # "Remote" could be either: it stays too


async def test_close_titles_in_two_countries_are_both_shown(ready):
    italy = _ad(ready, 1, "Remote, Italy", title="Senior Backend Engineer")
    spain = _ad(ready, 2, "Remote, Spain")
    assert _hidden(await _searched(ready, italy, spain)) == [[], []]


@pytest.mark.parametrize("locations", [("Remote", "Remote, Italy"), ("Remote, Italy", "Remote")])
async def test_an_ad_with_no_country_duplicates_the_only_one_it_can_be(ready, locations):
    ids = [_ad(ready, n, location) for n, location in enumerate(locations)]
    assert len(set(ids)) == 2
    assert _hidden(await _searched(ready, *ids)) == [[], ["job.duplicate"]]


def test_the_same_place_from_two_sources_is_one_job(ready):
    assert _ad(ready, 1, "Remote, Italy") == _ad(ready, 1, "Remote (Italy)", source="arbeitnow")
    assert _ad(ready, 2, "Milano, Italy") == _ad(ready, 2, "Milano (MI)", source="arbeitnow")


@pytest.mark.parametrize(
    ("board", "ads", "left"),
    [
        (("Remote", "ES"), [("Remote", "IT")], 2),
        (("Remote", "IT"), [("Remote", "IT")], 1),
        (("Remote", None), [("Remote", "IT"), ("Remote", "ES")], 3),
        ((None, "ES"), [(None, "IT")], 2),
    ],
)
async def test_an_ad_joins_a_board_job_only_in_its_country(ready, board, ads, left):
    ids = [_ad(ready, 0, board[0], source="greenhouse", country=board[1])]
    ids += [_ad(ready, n, where, country=country) for n, (where, country) in enumerate(ads, 1)]
    ctx = context(ready, ids)
    assert len(await employer_stage(candidates(ready, *dict.fromkeys(ids)), ctx)) == left


def _merged_by_0_1_1(store):
    """One job holding an Italian and a Spanish ad, as 0.1.1 stored them, with an application on it."""
    italy = _ad(store, 1, "Remote, Italy", salary_min=50000, currency="EUR", description="in Italy")
    spain = _ad(store, 2, "Remote, Spain", salary_min=30000, currency="EUR", description="in Spain")
    with store.conn:
        store.conn.execute("UPDATE job_sources SET job_id = ?", (italy,))
        store.conn.execute("DELETE FROM jobs WHERE id = ?", (spain,))
        store.conn.execute("UPDATE jobs SET dedupe_key = 'acme|backend engineer|remote'")
    applications.track(store, TrackApplication(job_id=italy))
    return italy


def _upgrade(store):
    with store.conn:
        dict(db.migrations())[456](store.conn)
    return [tuple(row) for row in store.conn.execute("SELECT id, dedupe_key FROM jobs ORDER BY id")]


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
async def test_a_wrongly_merged_job_splits_at_the_next_fetch(ready, order):
    kept = _merged_by_0_1_1(ready)
    assert _upgrade(ready) == [(kept, "acme|backend engineer|remote it")]
    ads = {1: ("Remote, Italy", 50000, "in Italy"), 2: ("Remote, Spain", 30000, "in Spain")}
    ids = {}
    for n in order:
        where, pay, text = ads[n]
        ids[n] = _ad(ready, n, where, salary_min=pay, currency="EUR", description=text)
    assert ids[1] == kept != ids[2]
    found = {job["id"]: job for job in load_jobs(ready.conn, set(ids.values()))}
    for n, job_id in ids.items():
        job = found[job_id]
        assert (job["location"], job["salary_min"], job["description"]) == ads[n]
        assert len(job["listings"]) == 1
    assert [row["job_id"] for row in ready.conn.execute("SELECT job_id FROM applications")] == [kept]
    italy, spain = await _searched(ready, ids[1], ids[2])
    assert _hidden([italy, spain]) == [["job.already_applied"], []]
    assert [flag.code for flag in spain.flags] == ["job.applied_same_role_elsewhere"]


def test_the_migration_never_merges_and_leaves_other_jobs_alone(ready):
    italy = _ad(ready, 1, "Remote, Italy")
    spain = _ad(ready, 2, "Remote", country="ES")
    for n, where in enumerate(("Remote", "Milano, Italy", "Madrid, Spain"), 3):
        _ad(ready, n, where, title="Dev")
    before = [tuple(row) for row in ready.conn.execute("SELECT id, dedupe_key FROM jobs ORDER BY id")]
    assert _upgrade(ready) == before
    with ready.conn:  # the key Italy's job would take is another job's
        for place, job_id in (("remote", italy), ("remote it", spain)):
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
    assert (row["job_id"], row["via"], json.loads(row["listings"])) == (old, None, [])
