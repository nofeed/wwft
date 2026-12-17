import logging
import sys
from dataclasses import replace
from datetime import date, timedelta

import numpy as np
import pytest
import respx
from conftest import RESUMES
from mcp import Client
from support.rules import NO_FLOORS, floors
from support.source_mocks import mock_sources
from support.stored import save_job

from wwft import embeddings, rank, scoring
from wwft.contracts import SearchFilters
from wwft.extraction.models import Extraction, Quoted, Salary, SpokenLanguage, Stated
from wwft.jobs import age_day, load_jobs
from wwft.messages import Message
from wwft.onboarding import import_resume
from wwft.packs import load_packs
from wwft.packs.localities import Gazetteer
from wwft.pipeline import Candidate, PipelineContext
from wwft.saved import create_profile, get_profile, save_profile
from wwft.search import _judge, match_job, scored, search_jobs
from wwft.server import build_server
from wwft.settings import SETTINGS, SettingError, current, set_setting
from wwft.sources import Job
from wwft.sources.adzuna import Adzuna
from wwft.sources.lever import Lever

REMOTE_WEIGHTS = SETTINGS["ranking.weights.remote"].default
FLOOR = {"amount": 45000, "currency": "EUR"}
ITALY = Gazetteer(load_packs(["it"]))
MILANO = ITALY.locate("Milano")
BERGAMO = ITALY.locate("Bergamo")


def _job(description="", extraction=None, remote="onsite", title="Backend Engineer", job_id=1):
    return {
        "id": job_id, "title": title, "description": description, "company": None, "remote": remote,
        "location": "Milano", "extraction": extraction or Extraction(), "remote_evidence": [],
    }  # fmt: skip


def _profile(**changes):
    profile = rank.Profile(
        weights=REMOTE_WEIGHTS,
        skills=frozenset({"ruby", "postgresql"}),
        preferred_stack=[],
        remote=None,
        spoken=None,
        floors=NO_FLOORS,
        commute=None,
    )
    return replace(profile, **changes)


def _score(job, profile=None, semantic=None, implied=frozenset()):
    return rank.score(job, profile or _profile(), semantic, implied)["score"]


def _pay(low, high, **changes):
    fields = {"quote": "RAL", "confidence": 0.9, "min": low, "max": high, "currency": "EUR"}
    return Salary(**(fields | {"period": "year", "pay_basis": "employee_gross"} | changes))


def _required(language, level=None, required="required"):
    return SpokenLanguage(quote=language, confidence=0.8, language=language, level=level, required=required)


def test_with_only_skills_known_the_score_is_the_skill_fit():
    job = _job("Ruby on Rails, Go, PostgreSQL.")
    fit, matched, missing = rank.keyword_match(job, _profile().skills)
    assert _score(job) == round(100 * fit)
    assert rank.score(job, _profile(), None, False) | {"score": 0} == {
        "score": 0,
        "matched_skills": ["PostgreSQL", "Ruby"],
        "missing_skills": ["Go"],
    }


def test_unknowns_neither_add_nor_subtract():
    unknown = _score(_job("Ruby."))
    paid = _score(_job("Ruby.", Extraction(salary=_pay(50000, 60000))), _profile(floors=floors(salary=FLOOR)))
    low = _score(_job("Ruby.", Extraction(salary=_pay(30000, 40000))), _profile(floors=floors(salary=FLOOR)))
    assert low < unknown < paid
    no_floor = _score(_job("Ruby.", Extraction(salary=_pay(30000, 40000))))
    languages_unknown = _score(_job("Ruby.", Extraction(spoken_languages=[_required("German")])))
    assert no_floor == languages_unknown == unknown


def test_with_every_known_part_weighted_zero_the_score_is_neutral():
    assert _score(_job("Ruby."), _profile(weights=dict.fromkeys(REMOTE_WEIGHTS, 0))) == 50


def test_semantic_fit_is_half_the_skill_part():
    job = _job("Ruby.")
    keyword = rank.keyword_match(job, _profile().skills)[0]
    assert _score(job, semantic=1.0) == round(100 * (keyword + 1.0) / 2)


def test_the_preferred_stack_raises_the_score_in_its_order():
    preferred = _profile(skills=frozenset(), preferred_stack=["ruby", "elixir", "python"])
    scores = [_score(_job(text), preferred) for text in ("Rails.", "Phoenix.", "Django.", "Java.")]
    assert scores == sorted(scores, reverse=True) and len(set(scores)) == 4
    assert scores[0] - scores[3] == rank.PREFERRED_POINTS


@pytest.mark.parametrize(
    ("wanted", "mode", "fit"),
    [
        ("remote", "remote", 1.0),
        ("any", "remote", 1.0),
        (None, "remote", None),
        ("remote", "onsite", 0.0),
        ("onsite", "remote", 0.0),
        ("hybrid", "remote", 1.0),
        ("onsite", "unknown", None),
        ("onsite", "onsite", None),
    ],
)
def test_location_fit_by_work_mode(wanted, mode, fit):
    assert rank.location_fit(_job(remote=mode), _profile(remote=wanted)) == fit


def test_an_unmeasured_work_mode_read_from_wording_does_not_score_zero():
    worded = _job(remote="onsite") | {"remote_evidence": ["in sede"]}
    assert rank.location_fit(worded, _profile(remote="remote")) is None
    stated = _job(remote="onsite")
    assert rank.location_fit(stated, _profile(remote="remote")) == 0.0


def test_a_remote_job_with_no_stated_preference_is_unknown_even_with_a_commute():
    commuter = _profile(commute=rank.Commute(ITALY, [MILANO], 30))
    assert rank.location_fit(_job(remote="remote"), commuter) is None


def _at(location, mode="onsite"):
    return _job(remote=mode) | {"location": location}


def test_onsite_and_hybrid_jobs_fit_by_distance_within_the_commute():
    commuter = _profile(remote="onsite", commute=rank.Commute(ITALY, [MILANO], 30))
    assert rank.location_fit(_at("Milano"), commuter) == 1.0
    sesto = rank.location_fit(_at("Sesto San Giovanni (MI)", "hybrid"), commuter)
    assert sesto == pytest.approx(1 - rank.distance_km(MILANO, ITALY.locate("Sesto San Giovanni")) / 30)
    assert 0.6 < sesto < 0.8  # about 9 km
    assert rank.location_fit(_at("Bergamo"), commuter) == 0.0  # about 46 km
    assert rank.distance_km(MILANO, ITALY.locate("Bergamo")) == pytest.approx(46, abs=2)
    assert rank.location_fit(_at("Atlantis"), commuter) is None
    assert rank.location_fit(_at(None), commuter) is None
    assert rank.location_fit(_at("Milano"), replace(commuter, commute=None)) is None
    assert commuter.commute.reaches("Sesto San Giovanni") and not commuter.commute.reaches("Bergamo")


def test_a_place_exactly_at_the_longest_commute_is_reached_with_no_fit():
    edge = rank.Commute(ITALY, [MILANO], rank.distance_km(MILANO, BERGAMO))
    assert edge.reaches("Bergamo")
    assert rank.location_fit(_at("Bergamo"), _profile(remote="onsite", commute=edge)) == 0.0


def test_the_nearest_of_several_places_counts():
    both = _profile(remote="onsite", commute=rank.Commute(ITALY, [MILANO, BERGAMO], 30))
    assert rank.location_fit(_at("Bergamo"), both) == rank.location_fit(_at("Milano"), both) == 1.0


def test_nearer_jobs_rank_higher_with_onsite_weights():
    commuter = _profile(
        remote="onsite",
        commute=rank.Commute(ITALY, [MILANO], 50),
        weights=SETTINGS["ranking.weights.onsite"].default,
    )
    near, far = _score(_at("Sesto San Giovanni"), commuter), _score(_at("Bergamo"), commuter)
    assert near > far


@pytest.mark.parametrize(
    ("pay", "fit"),
    [
        (_pay(50000, 60000), 1.0),
        (_pay(30000, 40000), 0.0),
        (_pay(40000, 50000), 0.5),
        (_pay(30000, 50000), 0.25),
        (_pay(45000, 60000), 1.0),
        (_pay(40000, 45000), 0.0),
        (_pay(50000, None), 1.0),
        (_pay(40000, None), None),
        (_pay(None, 40000), 0.0),
        (_pay(None, 50000), None),
        (_pay(50000, 60000, pay_basis="employee_net"), None),
        (_pay(50000, 60000, pay_basis=None), None),
        (_pay(50000, 60000, pay_basis=None, ral=True), 1.0),
        (_pay(50000, 60000, pay_basis="employee_gross", pay_basis_assumed=True), 1.0),
        (_pay(50000, 60000, pay_basis="freelance_fee"), None),
        (_pay(3000, 4000, period="month"), None),
        (_pay(50000, 60000, currency="USD"), 1.0),
        (_pay(50000, 60000, currency="AED"), None),
        (_pay(50000, 60000, doubtful=True), None),
        (None, None),
    ],
)
def test_salary_fit_compares_yearly_gross_pay_in_the_floor_currency(pay, fit):
    assert (
        rank.salary_fit(_job("Annuncio.", Extraction(salary=pay)), _profile(floors=floors(salary=FLOOR)))
        == fit
    )


def test_no_floor_no_salary_fit():
    assert rank.salary_fit(_job("Annuncio.", Extraction(salary=_pay(50000, 60000))), _profile()) is None


def test_pay_in_a_job_with_no_ad_text_is_not_scored():
    assert (
        rank.salary_fit(
            _job("", Extraction(salary=_pay(50000, 60000))), _profile(floors=floors(salary=FLOOR))
        )
        is None
    )


def test_part_time_pay_is_compared_only_with_the_part_time_floor():
    part_time = Extraction(
        salary=_pay(25000, 28000, part_time_pay=Quoted(quote="RAL part time", confidence=0.85)),
        working_time=Stated(value="part_time", quote="part time", confidence=0.9),
    )
    assert rank.salary_fit(_job("Annuncio.", part_time), _profile(floors=floors(salary=FLOOR))) is None
    part_floor = {"amount": 24000, "currency": "EUR"}
    assert (
        rank.salary_fit(
            _job("Annuncio.", part_time), _profile(floors=floors(salary=FLOOR, part_time=part_floor))
        )
        == 1.0
    )


def test_the_floor_allows_its_tolerance():
    near = Extraction(salary=_pay(41000, 44000))
    assert rank.salary_fit(_job("Annuncio.", near), _profile(floors=floors(salary=FLOOR))) == 0.0
    assert (
        rank.salary_fit(_job("Annuncio.", near), _profile(floors=floors(salary=FLOOR, tolerance_pct=10)))
        == 1.0
    )


def test_required_languages_count_at_their_level():
    spoken = _profile(spoken={"it": "native", "en": "B2"})
    fit = rank.language_fit
    assert fit(Extraction(spoken_languages=[_required("English", "B2")]), set(), spoken) == 1.0
    assert fit(Extraction(spoken_languages=[_required("English", "C1")]), set(), spoken) == 0.0
    assert (
        fit(Extraction(spoken_languages=[_required("Italian", "C2"), _required("German")]), set(), spoken)
        == 0.5
    )
    assert fit(Extraction(spoken_languages=[_required("German", required="optional")]), set(), spoken) is None
    assert fit(Extraction(spoken_languages=[_required("German", required="unknown")]), set(), spoken) is None


def test_implied_italian_lowers_the_language_part_only_without_italian():
    extraction = Extraction()
    english = _profile(spoken={"en": "C1"})
    assert rank.language_fit(extraction, {"Italian"}, english) == rank.IMPLIED_LANGUAGE_FIT
    assert rank.language_fit(extraction, {"Italian"}, _profile(spoken={"it": "B2"})) is None
    assert (
        rank.language_fit(extraction, {"German"}, _profile(spoken={"it": "B2"})) == rank.IMPLIED_LANGUAGE_FIT
    )
    assert rank.language_fit(extraction, set(), english) is None
    assert _score(_job("Ruby."), english, implied={"Italian"}) < _score(_job("Ruby."), english)


def test_evergreen_and_reserved_category_do_not_change_the_score():
    flagged = Extraction(
        evergreen=Stated[bool](value=True, quote="candidatura spontanea", confidence=0.9),
        reserved_category=Stated(value="l68_art1", quote="L. 68/99", confidence=0.9),
    )
    assert _score(_job("Ruby.", flagged)) == _score(_job("Ruby."))


def test_the_score_stays_at_most_100():
    top = _profile(preferred_stack=["ruby"], remote="remote")
    assert _score(_job("Ruby, PostgreSQL.", remote="remote"), top, semantic=1.0) == 100


@pytest.mark.parametrize(
    ("remote", "weights"),
    [
        ("remote", "ranking.weights.remote"),
        ("any", "ranking.weights.remote"),
        (None, "ranking.weights.remote"),
        ("onsite", "ranking.weights.onsite"),
        ("hybrid", "ranking.weights.onsite"),
    ],
)
def test_the_weight_set_follows_the_remote_preference(store, remote, weights):
    filters = SearchFilters(remote=remote)
    profile = scoring.profile(store.conn, filters, _judge(store, filters, [], set()))
    assert profile.weights == SETTINGS[weights].default
    assert scoring.weights_name(remote) == weights


def test_the_profile_reads_the_settings_and_the_search_floor(store):
    set_setting(store, "ranking.weights.onsite", {"skill": 1, "seniority": 0, "location": 0, "language": 0,
                                                  "salary": 0}, "user")  # fmt: skip
    for name, value in {
        "spoken_languages": [{"language": "it", "level": "native"}],
        "preferred_stack": ["Rails", "Elixir"],
        "salary_floor": {"amount": 70000, "currency": "EUR"},
        "part_time_floor": {"amount": 30000, "currency": "EUR"},
        "salary.floor_tolerance_pct": 5,
    }.items():
        set_setting(store, name, value, "user")
    near = rank.Commute(ITALY, [MILANO], 25)
    filters = SearchFilters(remote="onsite", salary_min=45000, currency="EUR")
    judge = replace(_judge(store, filters, [], set()), skills={"ruby"}, commute=near)
    assert scoring.profile(store.conn, filters, judge) == rank.Profile(
        weights={"skill": 1, "seniority": 0, "location": 0, "language": 0, "salary": 0},
        skills=frozenset({"ruby"}),
        preferred_stack=["ruby", "elixir"],
        remote="onsite",
        spoken={"it": "native"},
        floors=floors(salary=FLOOR, part_time={"amount": 30000, "currency": "EUR"}, tolerance_pct=5),
        commute=near,
    )


def test_the_gazetteer_is_built_only_for_a_commute_with_places(in_italy, monkeypatch):
    packs = load_packs(["it"])
    assert scoring.commute(in_italy.conn, ["Milano"], packs) is None
    set_setting(in_italy, "location.max_commute_km", 30, "user")
    monkeypatch.setattr(scoring, "Gazetteer", lambda packs: pytest.fail("built"))
    assert scoring.commute(in_italy.conn, None, packs) is None
    monkeypatch.undo()
    assert scoring.commute(in_italy.conn, ["Nowhere"], packs) is None
    assert scoring.commute(in_italy.conn, ["Milan", "Nowhere"], packs) == rank.Commute(ITALY, [MILANO], 30)


@pytest.mark.parametrize("entry", ["git", "Hotwire"])
def test_preferred_stack_refuses_what_can_never_raise_a_score(store, entry):
    with pytest.raises(SettingError, match=rf"preferred_stack: {entry.lower()} can never raise a score"):
        set_setting(store, "preferred_stack", ["Rails", entry], "user")


def _save(store, description, source_id):
    job = Job(
        source="lever", source_id=source_id, url=f"https://jobs.lever.co/x/{source_id}",
        title="Senior Backend Engineer", company=f"Company {source_id}", location="Milano", remote="onsite",
        description=description,
    )  # fmt: skip
    return save_job(store, Lever.info, job)


@pytest.fixture
def rails(ready):
    import_resume(ready, str(RESUMES / "rails.md"))
    rails_id = _save(ready, "Our stack: Ruby on Rails, PostgreSQL, Redis.", "r")
    go_id = _save(ready, "Our stack: Go, gRPC, Kubernetes, Redis.", "g")
    return ready, rails_id, go_id


async def test_on_a_rails_resume_a_rails_job_outranks_a_go_job_of_the_same_seniority_and_city(rails):
    store, rails_id, go_id = rails
    rails_job, go_job = await match_job(store, rails_id), await match_job(store, go_id)
    assert rails_job["set_aside"] is None and go_job["set_aside"] is None
    assert rails_job["score"] > go_job["score"]
    assert rails_job["matched_skills"] == ["PostgreSQL", "Redis", "Ruby"]
    assert go_job["missing_skills"] == ["Go", "Kubernetes"]
    assert current(store.conn, "skills") is not None  # prefilled from the resume, as a search does


async def test_an_onsite_job_in_italy_stating_no_language_is_flagged_and_ranks_lower(ready):
    set_setting(ready, "spoken_languages", [{"language": "en", "level": "C1"}], "user")
    silent = await match_job(
        ready, _save(ready, "Azienda italiana offre bonus annuale e buoni pasto. Ruby on Rails.", "s")
    )
    stated = await match_job(ready, _save(ready, "Our stack: Ruby on Rails. Italian is not required.", "n"))
    assert "Italian likely required, not stated" in silent["red_flags"]
    assert "Italian likely required, not stated" not in stated["red_flags"]
    assert silent["score"] < stated["score"]


async def test_match_job_scores_as_a_search_does_with_embeddings_on(rails):
    store, rails_id, go_id = rails
    set_setting(store, "ranking.embedding_model", embeddings.DEFAULT_MODEL, "user")
    together = {c.job["id"]: c.score["score"] for c in await scored(store, {rails_id, go_id})}
    alone = {job_id: (await match_job(store, job_id))["score"] for job_id in (rails_id, go_id)}
    assert together == alone
    off = await match_job(store, rails_id)
    set_setting(store, "ranking.embedding_model", "off", "user")
    assert (await match_job(store, rails_id))["score"] != off["score"]  # the semantic part acted


async def test_a_negative_cosine_counts_as_no_closeness(rails, monkeypatch):
    store, rails_id, _ = rails
    set_setting(store, "ranking.embedding_model", embeddings.DEFAULT_MODEL, "user")

    def opposite(name, cache_dir, texts):  # job texts hold a newline; resume chunks do not
        return np.array([[-1.0, 0.0] if "\n" in text else [1.0, 0.0] for text in texts], dtype=np.float32)

    monkeypatch.setattr(embeddings, "encode", opposite)
    semantic, _ = await scoring._semantic(store, load_jobs(store.conn, {rails_id}), [])
    assert semantic == {rails_id: 0.0}


async def test_a_job_within_the_commute_is_not_outside_your_locations(rails):
    store, _, _ = rails
    sesto = Job(
        source="lever", source_id="s", url="https://jobs.lever.co/x/s", title="Senior Backend Engineer",
        company="Company s", location="Sesto San Giovanni (MI)", remote="onsite", description="Ruby.",
    )  # fmt: skip
    sesto_id = save_job(store, Lever.info, sesto)
    assert (await match_job(store, sesto_id))["set_aside"] == "outside your locations"
    set_setting(store, "location.max_commute_km", 30, "user")
    assert (await match_job(store, sesto_id))["set_aside"] is None


async def test_match_job_explains_flags_and_why_it_would_be_set_aside(rails):
    store, rails_id, _ = rails
    set_setting(store, "role_families", ["frontend"], "user")
    set_setting(store, "locations", ["Roma"], "user")  # a second reason, after the deciding one
    found = await match_job(store, rails_id)
    assert found["set_aside"] == "other role family"
    assert isinstance(found["score"], int) and found["red_flags"] == ["Italian likely required, not stated"]
    with pytest.raises(SettingError, match="no job with id 999"):
        await match_job(store, 999)


def _candidate(job_id, description, flags=()):
    return Candidate(_job(description, job_id=job_id, remote="remote"), flags=list(flags))


def _context(store, filters):
    return PipelineContext(store, filters, set(), _judge(store, filters, [], set()), [], {})


async def test_the_stage_ranks_by_score_and_sets_aside_below_min_match(ready):
    set_setting(ready, "skills", ["ruby", "postgresql"], "user")
    candidates = [_candidate(1, "Go, Java."), _candidate(2, "Ruby, PostgreSQL."), _candidate(3, "Ruby, Go.")]
    duplicate = Message.of("job.duplicate", "duplicate")
    other = Candidate(_job("Ruby.", job_id=4), set_aside=[duplicate])
    low = Candidate(_job("Go, Java.", job_id=5), set_aside=[duplicate])
    ctx = _context(ready, SearchFilters(min_match=40))
    out = await scoring.score_stage([*candidates, other, low], ctx)
    assert [c.job["id"] for c in out] == [2, 3, 1, 4, 5]
    assert [m.code for m in out[4].set_aside] == ["job.duplicate", "job.below_match_threshold"]
    assert out[2].set_aside == [Message.of("job.below_match_threshold", "match below {floor}", floor=40)]
    assert out[2].score["score"] < 40 <= out[1].score["score"]
    assert out[3].score  # a job set aside earlier is scored too, for match_job and list_filtered
    assert ctx.ranking == {"model": "off", "semantic": "off", "weights": "ranking.weights.remote"}


async def test_the_stage_reads_the_implied_italian_flag(ready):
    set_setting(ready, "spoken_languages", [{"language": "en", "level": "C1"}], "user")
    flag = Message.of(
        "job.italian_likely_required", "{language} likely required, not stated", language="Italian"
    )
    out = await scoring.score_stage(
        [_candidate(1, "Ruby."), _candidate(2, "Ruby.", [flag])], _context(ready, SearchFilters())
    )
    assert [c.job["id"] for c in out] == [1, 2]
    assert out[0].score["score"] > out[1].score["score"]


async def test_the_stage_lowers_the_score_for_the_implied_language_the_flag_names(ready):
    set_setting(ready, "spoken_languages", [{"language": "it", "level": "native"}], "user")
    flag = {
        name: Message.of("job.italian_likely_required", "x", language=name) for name in ("Italian", "German")
    }
    out = await scoring.score_stage(
        [_candidate(1, "Ruby.", [flag["Italian"]]), _candidate(2, "Ruby.", [flag["German"]])],
        _context(ready, SearchFilters()),
    )
    assert [c.job["id"] for c in out] == [1, 2]
    assert out[0].score["score"] > out[1].score["score"]


async def test_scoring_runs_without_the_embeddings_extra(ready, monkeypatch):
    monkeypatch.setitem(sys.modules, "fastembed", None)
    out = await scoring.score_stage([_candidate(1, "Ruby.")], _context(ready, SearchFilters()))
    assert out[0].score["score"] > 0


def test_min_match_is_a_percentage():
    with pytest.raises(ValueError, match="less than or equal to 100"):
        SearchFilters(min_match=101)


def test_save_and_get_profile_with_provenance(ready):
    result = save_profile(ready, {"preferred_stack": ["Rails"], "remote": "nope", "colour": "red"}, None)
    assert result["refused"].keys() == {"remote", "colour"}
    assert "not a profile field" in result["refused"]["colour"]
    profile = result["profile"]
    assert profile["preferred_stack"] == {"value": ["ruby"], "layer": "global", "source": "user"}
    assert profile["remote"] == {"value": "any", "layer": "global", "source": "user"}
    assert profile["spoken_languages"] == {"value": None, "layer": "unknown", "source": "unknown"}
    assert profile["driving_licence"] == {"value": None, "layer": "default", "source": "default"}
    assert "sources.enabled" not in profile


def test_a_profile_override_and_the_protected_category_stays_masked(ready, caplog):
    caplog.set_level(logging.DEBUG)
    create_profile(ready, "italy")
    refused = save_profile(ready, {"protected_category": "yes", "remote": "onsite"}, "italy")["refused"]
    assert refused.keys() == {"protected_category"} and "wwft set" in refused["protected_category"]
    set_setting(ready, "profile:italy/protected_category", "yes", "user")  # the terminal path
    view = get_profile(ready.conn, "italy")
    assert view["protected_category"] == {"value": "set", "layer": "profile:italy", "source": "user"}
    assert view["remote"]["layer"] == "profile:italy"
    assert get_profile(ready.conn, None)["protected_category"]["value"] == "not set"
    assert "yes" not in caplog.text


async def test_profile_and_match_tools_over_mcp(rails):
    store, rails_id, _ = rails
    async with Client(build_server()) as client:
        saved = await client.call_tool("save_profile", {"fields": {"preferred_stack": ["ruby"]}})
        assert saved.structured_content["refused"] == {}
        got = await client.call_tool("get_profile", {})
        assert got.structured_content["preferred_stack"]["value"] == ["ruby"]
        matched = await client.call_tool("match_job", {"job_id": rails_id})
        assert matched.structured_content["matched_skills"] == ["PostgreSQL", "Redis", "Ruby"]
        missing = await client.call_tool("match_job", {"job_id": 999})
        assert missing.is_error
        unknown = await client.call_tool("get_profile", {"profile": "nobody"})
        assert unknown.is_error


@respx.mock
async def test_search_sorts_by_match_or_date_and_sets_aside_below_min_match(ready):
    mock_sources(respx.mock)
    set_setting(ready, "skills", ["ruby", "postgresql"], "user")
    old = Job(
        source="adzuna",
        source_id="old",
        url="https://www.adzuna.it/details/old",
        title="Backend Developer",
        company="Old Srl",
        location="Milano",
        posted_at=date.today() - timedelta(days=59),
        description="Ruby, PostgreSQL.",
    )  # 59 days: just inside verify.max_age_days, so verification keeps it
    old_id = save_job(ready, Adzuna.info, old, "2099-01-01T00:00:00+00:00")  # still current after the fetch
    by_match = await search_jobs(ready, SearchFilters())
    scores = [job["score"] for job in by_match["jobs"]]
    for category in {job["verification_category"] for job in by_match["jobs"]}:  # grouped first (spec 04)
        group = [job["score"] for job in by_match["jobs"] if job["verification_category"] == category]
        assert group == sorted(group, reverse=True)
    assert next(job["score"] for job in by_match["jobs"] if job["id"] == old_id) == max(scores)
    by_date = await search_jobs(ready, SearchFilters(sort="date"))
    ages = {job["id"]: age_day(job) for job in load_jobs(ready.conn, {row["id"] for row in by_date["jobs"]})}
    categories = [job["verification_category"] for job in by_date["jobs"]]
    assert categories == [job["verification_category"] for job in by_match["jobs"]]  # still grouped (Q2)
    assert len(set(categories)) > 1
    for category in set(categories):  # newest first within each group
        group = [ages[job["id"]] for job in by_date["jobs"] if job["verification_category"] == category]
        assert group == sorted(group, reverse=True)
    assert by_date["total"] == by_match["total"]
    assert old_id in ages  # an ATS-verified job from 2025 is older still
    strict = await search_jobs(ready, SearchFilters(min_match=max(scores)))
    below = sum(score < max(scores) for score in scores)
    assert strict["set_aside"][f"match below {max(scores)}"] == below
    assert strict["total"] == by_match["total"] - below


async def test_the_reserved_flag_is_the_same_whatever_the_protected_category(ready):
    job_id = _save(ready, "Ricerca riservata alle categorie protette (L. 68/99).", "p")
    unset = await match_job(ready, job_id)
    assert any("reserved for the protected categories (L. 68/99)" in flag for flag in unset["red_flags"])
    for value in ("no", "yes", "prefer_not_to_say"):
        set_setting(ready, "protected_category", value, "user")
        assert await match_job(ready, job_id) == unset


async def test_asking_the_candidate_to_pay_leads_the_red_flags(ready):
    job_id = _save(ready, "Bella presenza. È richiesta una quota di iscrizione al corso.", "q")
    flags = (await match_job(ready, job_id))["red_flags"]
    assert flags[:2] == [
        'asks the candidate to pay, a common sign of a scam: "È richiesta una quota di iscrizione al corso"',
        'may not comply with employment law: "Bella presenza"',
    ]


async def test_hide_evergreen_sets_an_open_application_aside(ready):
    job_id = _save(ready, "Candidatura spontanea: inviaci il tuo CV.", "p")
    shown = await match_job(ready, job_id)
    assert shown["set_aside"] is None
    assert any("open application, not a specific vacancy" in flag for flag in shown["red_flags"])
    set_setting(ready, "filters.hide_evergreen", "on", "user")
    hidden = await match_job(ready, job_id)
    assert hidden["set_aside"].startswith("open application, not a specific vacancy")
