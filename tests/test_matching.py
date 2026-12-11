import sys
from datetime import date, timedelta

import pytest
import respx
from conftest import RESUMES

from wwft import embeddings, rank
from wwft.onboarding import import_resume
from wwft.search import SearchFilters, search_jobs
from wwft.settings import (
    SettingError,
    current,
    mark_setup_complete,
    parse_text,
    preference_rows,
    set_setting,
    undo_change,
)
from wwft.skills import canonical, required_section, required_stack

TODAY = date.today().isoformat()


def remotive_job(job_id, title, description):
    return {
        "id": job_id, "url": f"https://remotive.com/remote-jobs/x/{job_id}", "title": title,
        "company_name": f"Company {job_id}", "job_type": "full_time", "publication_date": f"{TODAY}T09:00:00",
        "candidate_required_location": "Europe", "salary": "", "description": description,
    }  # fmt: skip


JOBS = [
    remotive_job(1, "Senior Backend Developer (Go)", "Microservices. Requirements: Go, gRPC."),
    remotive_job(2, "Backend Engineer (Python)", "Requirements: Python, Django, PostgreSQL. Payments APIs."),
    remotive_job(3, "Backend Engineer", "Requirements: Go and Python."),
    remotive_job(4, "Backend Engineer", "Requirements: 5 years with Go, Kubernetes. Nice to have: Python."),
    remotive_job(5, "Backend Engineer", "Our stack is mostly Go and gRPC microservices."),
]


@pytest.fixture
def python_resume(in_italy):
    store = in_italy
    import_resume(store, str(RESUMES / "python.md"))
    settings = {"role_families": ["backend"], "remote": "any", "embedding_model": embeddings.DEFAULT_MODEL}
    for name, value in settings.items():
        set_setting(store, name, value, "user")
    mark_setup_complete(store.conn)
    return store


async def _search(store):
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://remotive.com/api/remote-jobs").respond(json={"jobs": JOBS})
        mock.get(url__regex=r"https://(www\.arbeitnow\.com|api(\.eu)?\.lever\.co)/.*").respond(404)
        return await search_jobs(store, SearchFilters(sources=["remotive"]))


async def test_a_python_resume_never_sees_the_go_job(python_resume):
    result = await _search(python_resume)
    titles = {(job["title"], job["company"]) for job in result["jobs"]}
    assert ("Senior Backend Developer (Go)", "Company 1") not in titles
    assert ("Backend Engineer", "Company 4") not in titles
    assert result["set_aside"] == {"needs Go, not on your resume": 2}
    assert titles == {
        ("Backend Engineer (Python)", "Company 2"),
        ("Backend Engineer", "Company 3"),
        ("Backend Engineer", "Company 5"),
    }


async def test_the_python_job_ranks_above_a_go_heavy_one(python_resume):
    result = await _search(python_resume)
    order = [job["company"] for job in result["jobs"]]
    assert order.index("Company 2") < order.index("Company 5")
    python_job = next(job for job in result["jobs"] if job["company"] == "Company 2")
    assert python_job["matched_skills"] == ["PostgreSQL", "Python"]
    assert result["ranking"] == {"model": embeddings.DEFAULT_MODEL, "semantic": "on, with role-family fit"}


async def test_skills_are_prefilled_from_the_stored_resume(python_resume):
    assert current(python_resume.conn, "skills") is None
    await _search(python_resume)
    row = preference_rows(python_resume.conn)["skills"]
    assert row["source"] == "prefill"
    assert row["value"] == ["python", "postgresql", "redis", "docker", "aws"]


def _skills_change(result):
    [change] = [c for c in result["changes"] if c["field"] == "skills"]
    return change


async def test_the_skills_prefill_is_reported_once_with_its_undo_id(python_resume):
    change = _skills_change(await _search(python_resume))
    assert change["source"] == "prefill"
    assert change["after"] == current(python_resume.conn, "skills")
    assert "undo_change" in change["undo"] and str(change["change_id"]) in change["undo"]
    assert (await _search(python_resume))["changes"] == []


async def test_a_cleared_skills_value_is_not_prefilled_again(python_resume):
    await _search(python_resume)
    set_setting(python_resume, "skills", None, "user")
    again = await _search(python_resume)
    assert current(python_resume.conn, "skills") is None
    assert again["changes"] == []


async def test_an_undone_skills_prefill_stays_undone(python_resume):
    change = _skills_change(await _search(python_resume))
    undo_change(python_resume, change["change_id"])
    await _search(python_resume)
    assert current(python_resume.conn, "skills") is None


async def test_no_resume_means_no_prefill_and_a_later_resume_gets_one(in_italy):
    set_setting(in_italy, "role_families", ["backend"], "user")
    mark_setup_complete(in_italy.conn)
    assert (await _search(in_italy))["changes"] == []
    assert current(in_italy.conn, "skills") is None
    import_resume(in_italy, str(RESUMES / "python.md"))
    assert _skills_change(await _search(in_italy))["source"] == "prefill"


async def test_a_new_resume_rearms_the_prefill_while_skills_are_unknown(in_italy):
    set_setting(in_italy, "role_families", ["backend"], "user")
    mark_setup_complete(in_italy.conn)
    import_resume(in_italy, str(RESUMES / "minimal.md"))
    assert (await _search(in_italy))["changes"] == []
    import_resume(in_italy, str(RESUMES / "python.md"))
    assert _skills_change(await _search(in_italy))["source"] == "prefill"


async def test_a_new_resume_does_not_prefill_after_the_user_cleared_skills(python_resume):
    await _search(python_resume)
    set_setting(python_resume, "skills", None, "user")
    import_resume(python_resume, str(RESUMES / "en.md"))
    await _search(python_resume)
    assert current(python_resume.conn, "skills") is None


async def test_a_new_resume_does_not_prefill_after_the_user_undid_the_prefill(python_resume):
    undo_change(python_resume, _skills_change(await _search(python_resume))["change_id"])
    import_resume(python_resume, str(RESUMES / "en.md"))
    await _search(python_resume)
    assert current(python_resume.conn, "skills") is None


async def test_the_same_resume_is_not_extracted_again_once_prefilled(python_resume):
    await _search(python_resume)
    python_resume.conn.execute("DELETE FROM preferences WHERE field = 'skills'")
    assert (await _search(python_resume))["changes"] == []
    assert current(python_resume.conn, "skills") is None


async def test_skills_set_at_init_are_not_prefilled_again(python_resume):
    set_setting(python_resume, "skills", ["python"], "resume")
    result = await _search(python_resume)
    assert result["changes"] == []
    assert current(python_resume.conn, "skills") == ["python"]


async def test_own_skills_are_never_overwritten(python_resume):
    set_setting(python_resume, "skills", ["go"], "user")
    result = await _search(python_resume)
    assert current(python_resume.conn, "skills") == ["go"]
    assert "Company 1" in {job["company"] for job in result["jobs"]}


async def test_ranking_without_the_model(python_resume, fake_model):
    set_setting(python_resume, "embedding_model", "off", "user")
    result = await _search(python_resume)
    assert result["ranking"] == {"model": "off", "semantic": "off"}
    assert fake_model == []


async def test_an_unloadable_model_falls_back_to_skills_and_date(python_resume, offline_model):
    result = await _search(python_resume)
    assert result["ranking"]["semantic"] == "unavailable (OSError): skills and date only"
    assert result["total"] == 3


async def test_job_vectors_are_stored_once_per_model(python_resume, fake_model):
    await _search(python_resume)
    stored = python_resume.conn.execute("SELECT count(*) FROM job_vectors").fetchone()[0]
    fake_model.clear()
    await _search(python_resume)
    job_texts = [text for batch in fake_model for text in batch if "\n" in text]
    assert stored == 3 and job_texts == []


def test_chunks_cover_the_whole_resume_within_the_model_limit():
    text = (RESUMES / "python.md").read_text() + "\n" + "x" * 1200
    pieces = embeddings.chunks(text)
    assert all(len(piece) <= embeddings.CHUNK_CHARS for piece in pieces)
    assert "".join(pieces).replace(" ", "") == "".join(text.split())


def test_job_text_is_title_plus_the_first_500_characters():
    job = {"title": "Backend", "description": "y" * 2000}
    assert embeddings.job_text(job, embeddings.DEFAULT_MODEL) == "Backend\n" + "y" * 500
    assert embeddings.job_text(job, embeddings.E5_SMALL).startswith("passage: Backend")


@pytest.mark.parametrize(
    ("description", "section"),
    [
        ("About us. Requirements: Go, SQL. Nice to have: Rust.", ": Go, SQL. "),
        ("Requisiti: Java. Costituisce un plus: Go", ": Java. "),
        ("No headings here, just Go.", ""),
    ],
)
def test_required_section(description, section):
    assert required_section(description) == section


def test_required_stack_reads_title_and_requirements_only():
    assert required_stack("Backend (Go)", "") == {"go"}
    assert required_stack("Backend", "Requirements: PHP. Nice to have: Go") == {"php"}
    assert required_stack("Backend", "We love Go.") == set()
    assert required_stack("Go-to-market Manager", "") == set()


def test_skills_setting_uses_canonical_names(store):
    value = set_setting(
        store, "skills", parse_text("skills", "Golang, k8s, Python, Erlang, python"), "user"
    ).value
    assert value == ["go", "kubernetes", "python", "erlang"]


def test_embedding_model_setting(store):
    assert set_setting(store, "embedding_model", "off", "user").value == "off"
    assert set_setting(store, "embedding_model", embeddings.E5_SMALL, "user").value == embeddings.E5_SMALL
    with pytest.raises(SettingError, match="unknown model 'gpt'"):
        set_setting(store, "embedding_model", "gpt", "user")


def test_ranking_is_off_by_default_and_a_model_needs_the_extra(store, monkeypatch):
    assert current(store.conn, "ranking.embedding_model") == embeddings.OFF
    monkeypatch.setitem(sys.modules, "fastembed", None)
    assert set_setting(store, "embedding_model", "off", "user").value == "off"
    with pytest.raises(SettingError, match=r"pip install 'wwft\[embeddings\]'"):
        set_setting(store, "embedding_model", embeddings.DEFAULT_MODEL, "user")


@pytest.mark.parametrize(("age", "expected"), [(0, 1.0), (14, 1.0), (67, 0.5), (120, 0.0), (400, 0.0)])
def test_recency(age, expected):
    today = date(2026, 11, 27)
    assert rank.recency((today - timedelta(days=age)).isoformat(), today) == pytest.approx(expected)


def test_a_job_with_no_stated_date_ages_from_its_first_sighting():
    today = date(2026, 11, 27)
    job = {"title": "x", "description": "", "company": None, "posted_at": None, "updated_at": None}
    fresh = rank.score(job | {"first_seen_at": "2026-11-27T08:00:00+00:00"}, set(), rank.NEUTRAL, today)
    stale = rank.score(job | {"first_seen_at": "2026-01-02T08:00:00+00:00"}, set(), rank.NEUTRAL, today)
    assert fresh["score"] - stale["score"] == round(100 * rank.RECENCY)
    stated_later = job | {"posted_at": "2026-11-27", "first_seen_at": "2026-01-02T08:00:00+00:00"}
    assert rank.score(stated_later, set(), rank.NEUTRAL, today) == stale


def test_scaled_is_neutral_without_spread():
    assert rank.scaled({1: 0.8}) == {1: rank.NEUTRAL}
    assert rank.scaled({1: 0.8, 2: 0.8}) == {1: rank.NEUTRAL, 2: rank.NEUTRAL}
    assert rank.scaled({1: 0.2, 2: 0.6, 3: 1.0}) == {1: 0.0, 2: pytest.approx(0.5), 3: 1.0}


def test_canonical_keeps_unknown_skills():
    assert (canonical("Node.js"), canonical("COBOL")) == ("javascript", "cobol")


def test_company_names_and_noise_skills_do_not_count():
    job = {"title": "Demo Architect", "company": "GitLab", "description": "Show GitLab and Git on Linux."}
    assert rank.keyword_match(job, {"git"}) == (0.5, [], [])


def test_one_named_skill_proves_less_than_many():
    one = {"title": "x", "company": None, "description": "Python."}
    many = {"title": "x", "company": None, "description": "Python, Django, PostgreSQL, Redis, Docker, Java."}
    mine = {"python", "postgresql", "redis", "docker"}
    assert rank.keyword_match(one, mine)[0] < rank.keyword_match(many, mine)[0]


async def test_unclear_titles_rank_by_closeness_to_your_families(python_resume):
    with respx.mock(assert_all_called=False) as mock:
        jobs_ = [
            remotive_job(10, "Payments services, backend work", "Payments."),
            remotive_job(11, "Gardens and outdoor spaces", "Vendita."),
            remotive_job(12, "Agente di commercio", "Vendita."),
        ]
        mock.get("https://remotive.com/api/remote-jobs").respond(json={"jobs": jobs_})
        result = await search_jobs(python_resume, SearchFilters(sources=["remotive"]))
    assert result["set_aside"] == {"other role family": 1}
    assert [job["company"] for job in result["jobs"]] == ["Company 10", "Company 11"]
    assert all(job["flags"] == ["role family unclear"] for job in result["jobs"])
    assert result["ranking"]["semantic"] == "on, with role-family fit"
