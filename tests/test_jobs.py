from wwft.jobs import dedupe_key, load_jobs, save_listings
from wwft.sources import Job
from wwft.sources.adzuna import Adzuna
from wwft.sources.arbeitnow import Arbeitnow
from wwft.sources.lever import Lever
from wwft.sources.remotive import Remotive


def _listing(source, **fields):
    return Job(source=source, source_id="1", url=f"https://{source}.example/1", title="Dev", company="Acme",
               location="Milano", **fields)  # fmt: skip


def _save(store, info, job):
    save_listings(store.conn, info, [(dedupe_key(job, frozenset()), job)], "it", "2026-12-04T00:00:00+00:00")


def _job(store):
    (job,) = load_jobs(store.conn, {1})
    return job


def test_a_later_source_fills_what_the_first_left_empty(store):
    _save(store, Adzuna.info, _listing("adzuna", description="short"))
    _save(store, Remotive.info, _listing("remotive", remote="remote", hiring_region="Europe",
                                         salary_min=50000, salary_max=60000, currency="EUR"))  # fmt: skip
    job = _job(store)
    assert (job["remote"], job["hiring_region"], job["salary_min"], job["currency"]) == (
        "remote", "Europe", 50000, "EUR",
    )  # fmt: skip
    assert (job["description"], job["disagree"], len(job["listings"])) == ("short", [], 2)


def test_aggregators_that_disagree_keep_the_first_value_and_say_so(store):
    _save(store, Adzuna.info, _listing("adzuna", remote="hybrid", salary_min=40000))
    _save(store, Remotive.info, _listing("remotive", remote="remote", salary_min=45000))
    job = _job(store)
    assert (job["remote"], job["salary_min"], job["disagree"]) == ("hybrid", 40000, ["remote", "salary_min"])
    assert [listing["fields"]["remote"] for listing in job["listings"]] == ["hybrid", "remote"]


def test_the_employer_board_overrides_aggregators(store):
    _save(store, Adzuna.info, _listing("adzuna", remote="hybrid", salary_min=40000))
    _save(store, Lever.info, _listing("lever", remote="onsite", salary_min=42000))
    job = _job(store)
    assert (job["remote"], job["salary_min"], job["disagree"]) == ("onsite", 42000, [])


def test_a_source_updating_its_own_value_is_not_a_conflict(store):
    _save(store, Adzuna.info, _listing("adzuna", salary_min=40000))
    _save(store, Adzuna.info, _listing("adzuna", salary_min=41000))
    assert (_job(store)["salary_min"], _job(store)["disagree"]) == (41000, [])


def test_stated_work_mode_beats_wording_and_wording_never_beats_stated(store):
    _save(store, Adzuna.info, _listing("adzuna", remote="hybrid", remote_evidence=["ibrido"]))
    _save(store, Arbeitnow.info, _listing("arbeitnow", remote="remote"))
    job = _job(store)
    assert (job["remote"], job["remote_evidence"], job["disagree"]) == ("remote", [], [])
    _save(store, Remotive.info, _listing("remotive", remote="hybrid", remote_evidence=["ibrido"]))
    assert (_job(store)["remote"], _job(store)["disagree"]) == ("remote", [])
