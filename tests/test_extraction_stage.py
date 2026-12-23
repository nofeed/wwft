import asyncio
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest
import respx
from support.fake_source import FakeSource, register_sources
from support.source_mocks import mock_sources

from wwft import pipeline
from wwft.extraction import Extraction, stage
from wwft.extraction.stage import extract_stage
from wwft.pipeline import Candidate
from wwft.search import SearchFilters, search_jobs
from wwft.settings import mark_setup_complete, set_setting
from wwft.sources import Country, Job


def stored_extraction(conn, job):
    ctx = SimpleNamespace(store=SimpleNamespace(conn=conn))
    [done] = asyncio.run(extract_stage([Candidate(job)], ctx))  # type: ignore[arg-type]
    return done.job["extraction"]


def test_extraction_runs_in_a_worker_thread_and_the_connection_stays_on_the_loop(store, monkeypatch):
    threads = []
    real = stage.extract
    monkeypatch.setattr(stage, "extract", lambda job: threads.append(threading.current_thread()) or real(job))
    stored_extraction(store.conn, _insert(store.conn))
    assert threads and threading.main_thread() not in threads


def test_the_stage_stores_one_extraction_per_job_until_its_text_changes(store):
    conn = store.conn
    conn.execute(
        "INSERT INTO jobs (id, dedupe_key, title, remote, description, first_seen_at, last_seen_at) "
        "VALUES (1, 'k', 'Senior Java Developer', 'unknown', 'RAL: €40,000 - €50,000', 'x', 'x')"
    )
    job = {
        "id": 1,
        "title": "Senior Java Developer",
        "company": None,
        "country": None,
        "description": "RAL: €40,000 - €50,000",
    }
    first = stored_extraction(conn, job)
    assert first.salary and first.salary.min == 40000
    assert conn.execute("SELECT count(*) FROM extractions").fetchone()[0] == 1
    changed = job | {"description": "RAL: €45,000 - €55,000"}
    assert stored_extraction(conn, changed).salary.min == 45000
    assert conn.execute("SELECT count(*) FROM extractions").fetchone()[0] == 1
    assert stored_extraction(conn, changed).salary.min == 45000


async def test_the_extract_stage_attaches_the_extraction_to_each_candidate(store):
    store.conn.execute(
        "INSERT INTO jobs (id, dedupe_key, title, remote, description, first_seen_at, last_seen_at) "
        "VALUES (1, 'k', 'Chef', 'unknown', 'Salary: €2,000 per month', 'x', 'x')"
    )
    candidate = Candidate(
        {
            "id": 1,
            "title": "Chef",
            "company": None,
            "country": None,
            "description": "Salary: €2,000 per month",
        }
    )
    [done] = await extract_stage([candidate], SimpleNamespace(store=store))  # type: ignore[arg-type]
    assert done.job["extraction"].salary.period == "month"


def test_a_new_country_extracts_again_since_the_pay_basis_follows_its_convention(store):
    job = _insert(store.conn, "Salary: €30,000 a year")
    assert stored_extraction(store.conn, job).salary.pay_basis is None
    assert stored_extraction(store.conn, job | {"country": "IT"}).salary.pay_basis == "employee_gross"


def test_a_job_found_in_a_new_market_extracts_again(store):
    job = _insert(store.conn, "Salary: €30,000 a year")
    assert stored_extraction(store.conn, job).salary.pay_basis is None
    in_italy = job | {"listings": [{"scope": "it"}]}
    assert stored_extraction(store.conn, in_italy).salary.pay_basis == "employee_gross"


def test_the_migration_runs_in_lane_b_range(store):
    assert store.conn.execute("SELECT 1 FROM schema_migrations WHERE number = 150").fetchone()


def _insert(conn, description="RAL: €40,000 - €50,000", company=None):
    conn.execute(
        "INSERT INTO jobs (id, dedupe_key, title, company, remote, description, first_seen_at, last_seen_at) "
        "VALUES (1, 'k', 'Chef', ?, 'unknown', ?, 'x', 'x')",
        (company, description),
    )
    return {"id": 1, "title": "Chef", "company": company, "country": None, "description": description}


def _calls(monkeypatch):
    calls = []
    real = stage.extract
    monkeypatch.setattr(stage, "extract", lambda job: calls.append(job) or real(job))
    return calls


def test_a_stored_extraction_is_reused_until_the_extractor_or_the_company_changes(store, monkeypatch):
    job = _insert(store.conn)
    calls = _calls(monkeypatch)
    stored_extraction(store.conn, job)
    stored_extraction(store.conn, job)
    assert len(calls) == 1
    stored_extraction(store.conn, job | {"company": "Acme"})
    assert len(calls) == 2
    monkeypatch.setattr(stage, "EXTRACTOR_VERSION", stage.EXTRACTOR_VERSION + 1)
    stored_extraction(store.conn, job | {"company": "Acme"})
    assert len(calls) == 3


def test_a_change_to_the_structured_pay_recomputes_the_extraction(store):
    job = _insert(store.conn, description="Cook.")
    assert stored_extraction(store.conn, job).salary is None
    assert (
        stored_extraction(
            store.conn, job | {"salary_min": 30000.0, "currency": "EUR", "pay_period": "year"}
        ).salary.min
        == 30000
    )


def test_a_stored_payload_that_no_longer_validates_is_recomputed(store):
    job = _insert(store.conn)
    stored_extraction(store.conn, job)
    store.conn.execute("UPDATE extractions SET extraction = '{\"salary\": 3}'")
    assert stored_extraction(store.conn, job).salary.min == 40000
    store.conn.execute("UPDATE extractions SET extraction = 'not json'")
    assert stored_extraction(store.conn, job).salary.min == 40000


def test_deleting_a_job_deletes_its_extraction(store):
    job = _insert(store.conn)
    stored_extraction(store.conn, job)
    store.conn.execute("DELETE FROM jobs WHERE id = 1")
    assert store.conn.execute("SELECT count(*) FROM extractions").fetchone()[0] == 0


@respx.mock
async def test_a_real_search_gives_every_candidate_its_extraction(in_italy, monkeypatch):
    store = in_italy
    for name, value in {"sources.adzuna.app_id": "i", "sources.adzuna.app_key": "k"}.items():
        set_setting(store, name, value, "user")
    mark_setup_complete(store.conn)
    mock_sources(respx.mock)
    seen: list[Candidate] = []

    async def present(candidates, ctx):
        seen.extend(candidates)
        return candidates

    monkeypatch.setitem(pipeline.STAGES, "present", present)
    await search_jobs(store, SearchFilters())
    assert seen and all(isinstance(c.job.get("extraction"), Extraction) for c in seen)


class Listings(FakeSource):
    jobs: list[dict] = []

    async def search(self, query):
        return [{"id": n, **job} for n, job in enumerate(self.jobs)]

    def normalise(self, raw, ctx):
        return Job(
            source="fake",
            source_id=str(raw["id"]),
            url=f"https://fake.example/j/{raw['id']}",
            title=raw["title"],
            company=raw["company"],
            description=raw["description"],
            location="Milano",
            remote="remote",
        )


@pytest.mark.parametrize(
    ("description", "reason"),
    [
        ("Our team of Java experts builds a Java platform; you will use Java daily.", None),
        ("Requirements: you know Java. We offer: Kotlin pizza.", "needs Java, not on your resume"),
        (
            "The role: you will work with Java. Candidates must have strong Java skills.",
            "needs Java, not on your resume",
        ),
    ],
)
async def test_a_search_sets_a_job_aside_only_for_the_stack_asked_of_the_candidate(
    in_italy, monkeypatch, description, reason
):
    register_sources(monkeypatch, ("fake", "test_extraction_stage:Listings"))
    monkeypatch.setattr(Listings, "info", replace(FakeSource.info, countries={"it": Country("EUR")}))
    monkeypatch.setattr(
        Listings, "jobs", [{"title": "Backend Engineer", "company": "Acme", "description": description}]
    )
    for name, value in {
        "locations": ["Milano"], "remote": "any", "work_rights": ["EU"], "sources.enabled": ["fake"],
        "skills": ["cobol"],
    }.items():  # fmt: skip
        set_setting(in_italy, name, value, "user")
    mark_setup_complete(in_italy.conn)
    seen: list[Candidate] = []

    async def present(candidates, ctx):
        seen.extend(candidates)
        return candidates

    monkeypatch.setitem(pipeline.STAGES, "present", present)
    await search_jobs(in_italy, SearchFilters(sources=["fake"]))
    [candidate] = seen
    assert (candidate.set_aside[0].render() if candidate.set_aside else None) == reason


def test_editing_the_taxonomy_or_a_pack_invalidates_stored_extractions(store, monkeypatch):
    job = _insert(store.conn)
    calls = _calls(monkeypatch)
    stored_extraction(store.conn, job)
    stage._data_fingerprint.cache_clear()
    try:
        monkeypatch.setattr(stage, "installed_packs", lambda: [])
        stored_extraction(store.conn, job)
        assert len(calls) == 2
    finally:
        monkeypatch.undo()
        stage._data_fingerprint.cache_clear()
