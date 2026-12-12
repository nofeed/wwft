from datetime import UTC, date, datetime, timedelta

import pytest

from wwft.budget import Budget, record_fetch
from wwft.claims import normalize
from wwft.jobs import (
    age_day,
    current_job_ids,
    dates,
    dedupe_key,
    gender_forms,
    load_jobs,
    matching_ids,
    merged_fields,
    normalize_title,
    save_listings,
    with_stated_zone,
)
from wwft.packs import load_packs
from wwft.sources import Job
from wwft.sources.adzuna import Adzuna
from wwft.sources.arbeitnow import Arbeitnow
from wwft.sources.greenhouse import Greenhouse
from wwft.sources.lever import Lever
from wwft.sources.remotive import Remotive
from wwft.sources.workable import Workable

INFOS = {
    adapter.info.id: adapter.info for adapter in (Adzuna, Arbeitnow, Greenhouse, Lever, Remotive, Workable)
}


def _listing(source, **fields):
    return Job(source=source, source_id="1", url=f"https://{source}.example/1", title="Dev", company="Acme",
               location="Milano", **fields)  # fmt: skip


def _save(store, info, job):
    save_listings(
        store.conn,
        info,
        [(dedupe_key(job, frozenset(), gender_forms([])), job)],
        "it",
        "2026-12-04T00:00:00+00:00",
    )


def _job(store):
    (job,) = load_jobs(store.conn, {1})
    return job


def test_a_listing_keeps_the_scope_its_search_found_it_in(store):
    _save(store, Adzuna.info, _listing("adzuna"))
    assert [listing["scope"] for listing in _job(store)["listings"]] == ["it"]


def test_a_later_source_fills_what_the_first_left_empty(store):
    _save(store, Adzuna.info, _listing("adzuna", description="short"))
    stated = {"remote": "remote", "hiring_region": "Europe", "salary_min": 50000, "salary_max": 60000,
              "currency": "EUR", "employment_type": "full_time"}  # fmt: skip
    _save(store, Remotive.info, _listing("remotive", **stated))
    job = _job(store)
    assert (job["remote"], job["hiring_region"], job["salary_min"], job["currency"]) == (
        "remote", "Europe", 50000, "EUR",
    )  # fmt: skip
    assert (job["description"], job["disagree"], len(job["listings"])) == ("short", [], 2)
    assert job["employment_type"] == "full_time"


def test_a_job_keeps_the_earliest_posted_and_the_latest_updated_date(store):
    _save(store, Lever.info, _listing("lever", posted_at=date(2026, 11, 10), updated_at=date(2026, 11, 20)))
    _save(store, Lever.info, _listing("lever", posted_at=date(2026, 11, 12), updated_at=date(2026, 11, 25)))
    _save(store, Lever.info, _listing("lever"))
    assert (_job(store)["posted_at"], _job(store)["updated_at"]) == ("2026-11-10", "2026-11-25")


def _dates(store, infos=INFOS):
    return [message.render() for message in dates(_job(store), infos)]


@pytest.mark.parametrize(
    ("adapter", "verb"),
    [(Greenhouse, "posted"), (Workable, "posted"), (Lever, "created"), (Adzuna, "listed"),
     (Arbeitnow, "listed"), (Remotive, "listed")],
)  # fmt: skip
def test_each_source_date_is_labelled_for_what_it_is(store, adapter, verb):
    _save(store, adapter.info, _listing(adapter.info.id, posted_at=date(2026, 11, 10)))
    assert _dates(store) == [f"{verb} on {adapter.info.name} 2026-11-10", "first seen by wwft 2026-12-04"]


def test_dates_run_earliest_first_and_age_is_the_earlier_of_source_date_and_first_sighting(store):
    _save(
        store,
        Greenhouse.info,
        _listing("greenhouse", posted_at=date(2026, 12, 6), updated_at=date(2026, 12, 1)),
    )
    assert _dates(store) == [
        "updated 2026-12-01", "first seen by wwft 2026-12-04", "posted on Greenhouse 2026-12-06",
    ]  # fmt: skip
    assert age_day(_job(store)) == "2026-12-01"
    _save(store, Adzuna.info, _listing("adzuna", posted_at=date(2026, 11, 30)))
    assert age_day(_job(store)) == "2026-11-30"


def test_a_date_a_source_states_on_a_later_fetch_is_kept_and_never_erased(store):
    _save(store, Greenhouse.info, _listing("greenhouse"))
    _save(store, Greenhouse.info, _listing("greenhouse", posted_at=date(2026, 1, 10)))
    _save(store, Greenhouse.info, _listing("greenhouse"))
    assert _dates(store)[0] == "posted on Greenhouse 2026-01-10"
    assert age_day(_job(store)) == "2026-01-10"


def test_same_day_postings_of_one_job_on_one_source_show_one_date(store):
    _save(store, Workable.info, _listing("workable", posted_at=date(2026, 11, 10)))
    _save(
        store,
        Workable.info,
        _listing("workable", posted_at=date(2026, 11, 10)).model_copy(update={"source_id": "2"}),
    )
    assert len(_job(store)["listings"]) == 2
    assert _dates(store) == ["posted on Workable 2026-11-10", "first seen by wwft 2026-12-04"]


def test_a_source_no_longer_installed_lists_its_date_under_its_id(store):
    _save(store, Lever.info, _listing("lever", posted_at=date(2026, 11, 10)))
    assert _dates(store, {}) == ["listed on lever 2026-11-10", "first seen by wwft 2026-12-04"]
    assert age_day(_job(store)) == "2026-11-10"


def test_aggregators_that_disagree_keep_the_first_value_and_say_so(store):
    _save(store, Adzuna.info, _listing("adzuna", remote="hybrid", salary_min=40000))
    _save(store, Remotive.info, _listing("remotive", remote="remote", salary_min=45000))
    job = _job(store)
    assert (job["remote"], job["salary_min"], job["disagree"]) == ("hybrid", 40000, ["remote", "salary_min"])
    assert [listing["fields"]["remote"] for listing in job["listings"]] == ["hybrid", "remote"]


@pytest.mark.parametrize("order", [("adzuna", "lever"), ("lever", "adzuna")])
def test_the_employer_board_comes_first_whatever_the_save_order(store, order):
    listings = {
        "adzuna": (Adzuna.info, _listing("adzuna", remote="hybrid", salary_min=40000, description="")),
        "lever": (Lever.info, _listing("lever", remote="onsite", salary_min=42000, description="Full ad")),
    }
    for source in order:
        _save(store, *listings[source])
    job = _job(store)
    assert (job["remote"], job["salary_min"], job["disagree"]) == ("onsite", 42000, ["remote", "salary_min"])
    assert job["description"] == "Full ad"  # the first listing's was empty


def test_disagreement_clears_when_sources_agree_again(store):
    _save(store, Adzuna.info, _listing("adzuna", salary_min=40000, employment_type="full_time"))
    _save(store, Remotive.info, _listing("remotive", salary_min=45000, employment_type="contract"))
    assert _job(store)["disagree"] == ["salary_min", "employment_type"]
    _save(store, Remotive.info, _listing("remotive", salary_min=40000, employment_type="full_time"))
    assert _job(store)["disagree"] == []


def test_a_source_updating_its_own_value_is_not_a_conflict(store):
    _save(store, Adzuna.info, _listing("adzuna", salary_min=40000))
    _save(store, Adzuna.info, _listing("adzuna", salary_min=41000))
    assert (_job(store)["salary_min"], _job(store)["disagree"]) == (41000, [])


def test_wording_only_counts_when_no_listing_states_a_work_mode(store):
    _save(store, Adzuna.info, _listing("adzuna", remote="hybrid", remote_evidence=["ibrido"]))
    assert (_job(store)["remote"], _job(store)["remote_evidence"]) == ("hybrid", ["ibrido"])
    _save(store, Arbeitnow.info, _listing("arbeitnow", remote="remote"))
    job = _job(store)
    assert (job["remote"], job["remote_evidence"], job["disagree"]) == ("remote", [], [])
    _save(store, Remotive.info, _listing("remotive", remote="hybrid", remote_evidence=["ibrido"]))
    assert (_job(store)["remote"], _job(store)["disagree"]) == ("remote", [])


def test_the_same_place_spelled_twice_is_one_place():
    listings = [{"location": "Milano"}, {"location": "Milano, Lombardia"}, {"location": "Roma"}, {}]
    merged = merged_fields(listings)
    assert (merged["location"], merged["disagree"], merged["remote"]) == ("Milano · Roma", None, "unknown")


def test_a_failed_fetch_after_a_good_one_still_serves_the_good_one(store):
    _save(store, Adzuna.info, _listing("adzuna"))
    record_fetch(store.conn, "adzuna", "it", "ok", "2026-12-04T00:00:00+00:00")
    record_fetch(store.conn, "adzuna", "it", "failed", "2026-12-05T00:00:00+00:00")
    assert current_job_ids(store.conn, "adzuna", "it") == {1}


def test_the_budget_frees_up_when_its_oldest_request_leaves_the_window(store):
    now = datetime.now(UTC)
    with store.conn:
        for seconds in (50, 10):
            store.conn.execute(
                "INSERT INTO source_fetches (source, scope, kind, status, at) "
                "VALUES ('a', 'it', 'request', '200', ?)",
                ((now - timedelta(seconds=seconds)).isoformat(),),
            )
    budget = Budget(store.conn, "a", 2)
    assert budget.left() == 0
    assert abs((budget.next_slot() - (now + timedelta(seconds=10))).total_seconds()) < 1
    assert Budget(store.conn, "a", 3).left() == 1


def test_a_stated_time_zone_is_kept_apart_from_the_hiring_region(store):
    job = with_stated_zone(_listing("remotive", remote="remote", hiring_region="Europe, CET +/- 3 hours"))
    _save(store, Remotive.info, job)
    stored = _job(store)
    assert (stored["hiring_region"], stored["stated_zone"]) == ("Europe", "CET +/- 3 hours")


def test_the_description_follows_the_employer_board_and_its_edits(store):
    _save(store, Adzuna.info, _listing("adzuna", description="short snippet"))
    assert _job(store)["description"] == "short snippet"
    store.conn.execute("INSERT INTO job_vectors (job_id, model, vector) VALUES (1, 'm', x'00')")
    _save(store, Lever.info, _listing("lever", description="full kubernetes description"))
    assert _job(store)["description"] == "full kubernetes description"
    assert matching_ids(store.conn, "kubernetes") == {1}
    assert store.conn.execute("SELECT count(*) FROM job_vectors").fetchone()[0] == 0
    store.conn.execute("INSERT INTO job_vectors (job_id, model, vector) VALUES (1, 'm', x'00')")
    _save(store, Lever.info, _listing("lever", description="edited terraform text"))
    assert _job(store)["description"] == "edited terraform text"
    assert (matching_ids(store.conn, "kubernetes"), matching_ids(store.conn, "terraform")) == (set(), {1})
    store.conn.execute("INSERT INTO job_vectors (job_id, model, vector) VALUES (1, 'm', x'00')")
    _save(store, Adzuna.info, _listing("adzuna", description="short snippet"))
    assert store.conn.execute("SELECT count(*) FROM job_vectors").fetchone()[0] == 1


def _vectors(store):
    return store.conn.execute("SELECT count(*) FROM job_vectors").fetchone()[0]


def _add_vector(store):
    store.conn.execute("INSERT INTO job_vectors (job_id, model, vector) VALUES (1, 'm', x'00')")


def test_a_job_stored_before_descriptions_were_kept_keeps_its_text(store):
    _save(store, Lever.info, _listing("lever", description="FULL LEVER TEXT"))
    store.conn.execute("UPDATE job_sources SET fields = json_remove(fields, '$.description')")
    _add_vector(store)
    _save(store, Adzuna.info, _listing("adzuna", description="snippet"))
    assert (_job(store)["description"], _vectors(store)) == ("FULL LEVER TEXT", 1)


def test_an_emptied_listing_never_blanks_the_job(store):
    _save(store, Lever.info, _listing("lever", description="FULL LEVER TEXT"))
    _save(store, Lever.info, _listing("lever", description=""))
    assert _job(store)["description"] == "FULL LEVER TEXT"


def test_with_two_employer_boards_the_first_one_wins(store):
    _save(store, Lever.info, _listing("lever", description="lever text"))
    _save(store, Lever.info, _listing("greenhouse", description="greenhouse text"))
    assert _job(store)["description"] == "lever text"


def test_a_literal_unknown_description_is_empty(store):
    _save(store, Lever.info, _listing("lever", description="FULL LEVER TEXT"))
    _save(store, Lever.info, _listing("lever", description="unknown"))
    assert _job(store)["description"] == "FULL LEVER TEXT"


@pytest.mark.parametrize(
    "title",
    [
        "Sviluppatore/a Backend",
        "Sviluppatore / a backend",
        "Sviluppatore Backend (m/f)",
        "Sviluppatore backend (M/F/X)",
        "sviluppatore backend (m/w/d)",
        "Sviluppatore Backend (H/F)",
    ],
)
def test_title_gender_forms_do_not_tell_jobs_apart(title):
    forms = gender_forms(load_packs(["it"]))
    job = _listing("lever").model_copy(update={"title": title})
    assert dedupe_key(job, frozenset(), forms) == "acme|sviluppatore backend|milano"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Dottore/essa commercialista", "dottore commercialista"),
        ("Commesso/a, part time", "commesso, part time"),
        ("Sales/Account Manager", "sales/account manager"),
        ("Frontend/Angular developer", "frontend/angular developer"),
        ("Operaio 3/A", "operaio 3/a"),
        ("Data/A.I. Engineer", "data/a.i. engineer"),
        ("Cercasi commesso/a.", "cercasi commesso."),
    ],
)
def test_only_whole_gender_forms_are_dropped(title, expected):
    assert normalize_title(title, gender_forms(load_packs(["it"]))) == expected
    assert normalize_title(title, gender_forms([])) == normalize(title)
