import ast
import re
import sqlite3
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import pytest
from mcp import Client
from support.rules import floors, rules
from support.rules import judge as make_judge

import wwft
from wwft import db, embeddings, messages, pipeline, scoring, search
from wwft.contracts import ReasonCode, ResultRow, SearchFilters, SetAside
from wwft.extraction.models import ContractType, Extraction, Salary
from wwft.messages import Message, t
from wwft.packs import Seniority
from wwft.paths import resolve_paths
from wwft.pay import ECB_SNAPSHOT
from wwft.server import ALWAYS_ALLOWED, SETUP_REQUIRED, build_server
from wwft.settings import ALIASES, DECLARED, NO_DEFAULT, SETTINGS

SRC = Path(wwft.__file__).parent
CODE = re.compile(r"^[a-z_]+(\.[a-z_0-9]+)+$")


def _message_calls():
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            name = function.id if isinstance(function, ast.Name) else getattr(function, "attr", "")
            owner = getattr(function, "value", None)
            is_message = name == "t" or (name == "of" and getattr(owner, "id", "") == "Message")
            if is_message and path.name != "messages.py":  # messages.py renders a code it was given
                yield path.name, node


def test_every_message_has_a_dotted_code_and_a_default():
    calls = list(_message_calls())
    assert len(calls) > 30
    for where, node in calls:
        code = node.args[0]
        assert isinstance(code, ast.Constant), f"{where}:{node.lineno} code is not a literal"
        assert CODE.match(code.value), f"{where}:{node.lineno} {code.value!r} is not a dotted code"
        assert len(node.args) >= 2, f"{where}:{node.lineno} {code.value!r} has no default"


def test_every_search_reason_code_is_in_the_enum():
    codes = {node.args[0].value for _, node in _message_calls() if node.args[0].value.startswith("job.")}
    assert codes
    assert {code.removeprefix("job.") for code in codes} <= {code.value for code in ReasonCode}


def test_a_locale_catalog_replaces_the_default_without_touching_the_call_site(monkeypatch):
    assert t("x.y", "hello {name}", name="Ada") == "hello {name}".format(name="Ada")
    monkeypatch.setitem(messages.CATALOGS, "it", {"x.y": "ciao {name}"})
    monkeypatch.setattr(messages, "LOCALE", "it")
    assert t("x.y", "hello {name}", name="Ada") == "ciao Ada"
    assert t("x.other", "hello") == "hello"


def test_result_row_leaves_unfilled_fields_out_and_carries_the_new_ones():
    base = {
        "id": 1, "title": "T", "company": None, "location": None, "remote": "remote",
        "work_mode_evidence": None, "salary": None, "date": "first seen by wwft 2026-12-04", "sources": [],
        "flags": [],
    }  # fmt: skip
    assert list(ResultRow(**base).output()) == list(base)
    assert ResultRow(**base).output() == base
    aside = SetAside(code=ReasonCode.BLACKLISTED, explanation="on your list", evidence="Acme")
    row = ResultRow(**base, set_aside=[aside], already_applied="on 3 Nov via Adzuna")
    assert row.output()["set_aside"] == [
        {"code": "blacklisted", "explanation": "on your list", "evidence": "Acme"}
    ]


async def test_stages_run_in_the_fixed_order_and_a_lane_adds_one_by_registering(monkeypatch):
    assert pipeline.STAGE_ORDER == (
        "normalise", "employer", "extract", "lists", "filters", "score", "verify", "present",
    )  # fmt: skip
    assert set(pipeline.STAGES) == set(pipeline.STAGE_ORDER)
    monkeypatch.setattr(pipeline, "STAGES", dict.fromkeys(pipeline.STAGE_ORDER, pipeline.pass_through))
    assert await pipeline.run(None) == []  # type: ignore[arg-type]
    seen: list[str] = []

    for name in ("present", "extract"):

        @pipeline.stage(name)
        async def recorded(candidates, ctx, name=name):
            seen.append(name)
            return [*candidates, name]

    assert await pipeline.run(None) == ["extract", "present"]  # type: ignore[arg-type]
    assert seen == ["extract", "present"]


def _fake_migrations(monkeypatch, tmp_path, numbers):
    for number in numbers:
        (tmp_path / f"{number:04d}_t.sql").write_text(f"INSERT INTO log VALUES ({number});")
    monkeypatch.setattr(db, "files", lambda _: tmp_path)


def test_every_migration_is_in_core_or_a_lane_range():
    numbers = [number for number, _ in db.migrations()]
    assert numbers
    assert all(any(number in r for r in db.MIGRATION_RANGES.values()) for number in numbers)
    ranges = list(db.MIGRATION_RANGES.values())
    assert all(a.stop == b.start for a, b in zip(ranges, ranges[1:], strict=False))
    assert (ranges[0].start, ranges[-1].stop) == (1, 500)


def test_migrations_apply_in_numeric_order_across_ranges(monkeypatch, tmp_path):
    _fake_migrations(monkeypatch, tmp_path, [150, 99, 100])
    assert [number for number, _ in db.migrations()] == [99, 100, 150]
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE log (n INTEGER)")
    db.migrate(conn)
    assert [row[0] for row in conn.execute("SELECT n FROM log ORDER BY rowid")] == [99, 100, 150]
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 150


def test_every_setting_is_declared_once_with_a_description_and_a_valid_default():
    names = [spec.name for spec in DECLARED]
    assert len(names) == len(set(names)) == len(SETTINGS)
    assert all(spec.help.strip() for spec in DECLARED)
    for spec in DECLARED:
        if spec.default not in (NO_DEFAULT, None):  # None: no override of the packs' own list
            assert spec.type.validate_python(spec.default) == spec.default
    assert not set(ALIASES) & set(names)
    assert set(ALIASES.values()) <= set(names)


async def test_every_tool_is_gated_or_on_the_exemption_list():
    assert {
        "setup", "update_preferences", "undo_change", "status", "list_markets", "set_markets",
    } == ALWAYS_ALLOWED  # fmt: skip
    async with Client(build_server()) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert tools > ALWAYS_ALLOWED
        for name in sorted(tools - ALWAYS_ALLOWED):
            result = await client.call_tool(name, {})
            assert result.is_error
            assert result.content[0].text == SETUP_REQUIRED, f"{name} is neither gated nor exempt"


def test_declared_defaults_are_the_ones_from_before_c0():
    before = {
        "ranking.embedding_model": embeddings.OFF, "sources.enabled": [], "sources.disabled": [],
        "sources.rate_limits": {}, "sources.max_wait_seconds": 2.0,
        "sources.adzuna.max_locations_per_search": 5, "remote.region_coverage": {},
        "search.page_cache_minutes": 30, "remote.respect_region_restrictions": True,
        "remote.timezone_overlap_check": True, "remote.min_overlap_hours": 4, "work_mode.phrases": None,
        "sources.companies": [],
    }  # fmt: skip
    c0b = {
        "part_time_floor": None, "driving_licence": None, "own_car": None, "shifts_ok": None,
        "travel_ok": None, "protected_category": None, "salary.floor_tolerance_pct": 0,
        "salary.assume_gross_annual": True, "filters.hide_evergreen": False, "location.max_commute_km": None,
        "applications.reapply_after_days": 180, "applications.no_response_days": 30,
        "applications.generic_title_per_week": 10,
        "ranking.weights.remote": {"skill": 50, "seniority": 20, "location": 15, "language": 10, "salary": 5},
        "ranking.weights.onsite": {
            "skill": 35, "seniority": 15, "location": 30, "language": 10, "salary": 10,
        },
    }  # fmt: skip
    lane_e = {
        "verify.top_n": 20,
        "min_verification": "unverifiable",
        "verify.max_age_days": 60,
        "resume.max_download_mb": 10,
    }
    lane_g = {"preferred_stack": None}  # optional, so setup does not ask for it
    lane_f = {
        "day_rate_floor": None, "excluded_seniority": [], "excluded_contract_type": [],
        "excluded_primary_stack": [], "excluded_families": [], "filters.hide_ad_languages": [],
    }  # fmt: skip
    lane_h = {"currency.rates": ECB_SNAPSHOT}
    defaults = {spec.name: spec.default for spec in DECLARED if spec.default is not NO_DEFAULT}
    assert defaults == before | c0b | lane_e | lane_g | lane_f | lane_h
    assert "freelance_floor" not in SETTINGS  # R4
    assert SETTINGS["sources.max_wait_seconds"].default == 2.0
    assert SETTINGS["search.page_cache_minutes"].default == 30


def test_each_lane_has_its_spec_range():
    assert {lane: (r.start, r.stop) for lane, r in db.MIGRATION_RANGES.items()} == {
        "core": (1, 100), "A": (100, 150), "B": (150, 200), "C": (200, 250), "D": (250, 300),
        "E": (300, 350), "F": (350, 400), "G": (400, 450), "H": (450, 500),
    }  # fmt: skip
    assert db.MIGRATION_RANGES["A"] == range(100, 150)


def _applied(conn):
    return [row[0] for row in conn.execute("SELECT n FROM log ORDER BY rowid")]


def _log_conn():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE log (n INTEGER)")
    return conn


def test_a_migration_numbered_below_the_highest_applied_still_runs(monkeypatch, tmp_path):
    _fake_migrations(monkeypatch, tmp_path, [199, 200])
    conn = _log_conn()
    db.migrate(conn)
    _fake_migrations(monkeypatch, tmp_path, [120, 11])
    db.migrate(conn)
    assert _applied(conn) == [199, 200, 11, 120]
    db.migrate(conn)
    assert _applied(conn) == [199, 200, 11, 120]
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 200


def test_the_runner_still_backs_up_before_an_upgrade(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "migrations", lambda: [(1, "CREATE TABLE a (x);")])
    paths = resolve_paths()
    db.open_db(paths).close()
    monkeypatch.setattr(db, "migrations", lambda: [(1, "CREATE TABLE a (x);"), (2, "CREATE TABLE b (x);")])
    db.open_db(paths).close()
    assert [p.name for p in paths.data_dir.glob("wwft.db.bak-*")] == ["wwft.db.bak-1"]


def _flag(code):
    return Message.of(f"job.{code}", code)


def _row_job(number):
    return {
        "id": number, "title": f"Job {number}", "company": None, "location": None, "country": None,
        "remote": "remote", "remote_evidence": None, "salary_min": None, "salary_max": None, "currency": None,
        "posted_at": None, "updated_at": None, "first_seen_at": "2026-12-04T00:00:00+00:00", "listings": [],
        "description": "x", "extraction": Extraction(),
    }  # fmt: skip


class _Judge:
    skills: set[str] = set()
    today = date.today()

    def verdict(self, job):
        return [], [_flag("hybrid_option")]


@pytest.fixture
def stub_stages(monkeypatch):
    monkeypatch.setattr(pipeline, "STAGES", dict.fromkeys(pipeline.STAGE_ORDER, pipeline.pass_through))
    ctx = SimpleNamespace(judge=_Judge(), sources={})

    @pipeline.stage("normalise")
    async def normalise(_, ctx):
        return [pipeline.Candidate(_row_job(n)) for n in (1, 2, 3, 4)]

    @pipeline.stage("lists")
    async def lists(candidates, ctx):
        aside = Message.of("job.blacklisted", "on your list")
        for c in candidates[1::2]:
            c.set_aside.append(aside)
            c.flags.append(_flag("sources_disagree"))
        return candidates

    return ctx


async def test_core_filters_add_to_an_earlier_stages_set_aside_and_flags(stub_stages):
    pipeline.stage("filters")(search._filters)
    pipeline.stage("present")(search._present)
    out = await pipeline.run(stub_stages)
    aside = [c for c in out if c.set_aside]
    assert [c.job["id"] for c in aside] == [2, 4]
    codes = {(c.set_aside[0].code, c.row.set_aside[0].code) for c in aside}
    assert codes == {("job.blacklisted", "blacklisted")}
    assert [m.code for m in aside[0].flags] == ["job.sources_disagree", "job.hybrid_option"]
    assert "set_aside" not in out[0].row.output()
    assert [m.code for m in out[0].flags] == ["job.hybrid_option"]


async def test_every_stage_runs_and_no_candidate_is_dropped_reordered_or_cleared(stub_stages):
    seen = []

    def watch(name):
        async def stage(candidates, ctx):
            seen.append((name, [c.job["id"] for c in candidates], [bool(c.set_aside) for c in candidates]))
            return candidates

        return stage

    for name in ("employer", "extract", "verify"):
        pipeline.STAGES[name] = watch(name)
    pipeline.stage("filters")(search._filters)
    pipeline.stage("present")(search._present)
    out = await pipeline.run(stub_stages)
    assert [name for name, *_ in seen] == ["employer", "extract", "verify"]
    assert [ids for _, ids, _ in seen] == [[1, 2, 3, 4]] * 3
    assert [aside for _, _, aside in seen] == [[False] * 4, [False] * 4, [False, True, False, True]]
    assert [c.job["id"] for c in out] == [1, 2, 3, 4]
    assert [bool(c.set_aside) for c in out] == [False, True, False, True]
    assert [c.row is not None for c in out] == [True] * 4


async def test_a_lane_wraps_a_core_stage_and_adds_to_its_result(stub_stages):
    pipeline.stage("filters")(search._filters)
    core = pipeline.STAGES["filters"]

    async def wrapped(candidates, ctx):
        out = await core(candidates, ctx)
        out[0].flags.append(_flag("family_unclear"))
        return out

    pipeline.STAGES["filters"] = wrapped
    out = await pipeline.run(stub_stages)
    assert [m.code for m in out[0].flags] == ["job.hybrid_option", "job.family_unclear"]


def test_a_stage_registers_once_and_only_by_a_known_name(monkeypatch):
    monkeypatch.setattr(pipeline, "STAGES", dict.fromkeys(pipeline.STAGE_ORDER, pipeline.pass_through))
    pipeline.stage("score")(scoring.score_stage)
    with pytest.raises(ValueError, match="'score' is already registered"):
        pipeline.stage("score")(scoring.score_stage)
    with pytest.raises(KeyError):
        pipeline.stage("unknown")(scoring.score_stage)


def test_the_salary_floor_reason_keeps_its_text_and_gets_its_enum_code():
    floor = rules(floors=floors(salary={"amount": 50000, "currency": "EUR"}))
    judge = make_judge(SearchFilters(), rules=floor)
    pay = Salary(quote="RAL 40.000", confidence=0.9, max=40000, currency="EUR", period="year", ral=True)
    job = _row_job(1) | {
        "remote": "onsite", "disagree": [], "posted_at": None, "extraction": Extraction(salary=pay),
    }  # fmt: skip
    (reason,), _ = judge.verdict(job)
    assert (reason.code, reason.general()) == ("job.below_salary_floor", "below your salary floor")
    assert ReasonCode.BELOW_SALARY_FLOOR.value == reason.code.removeprefix("job.")


def test_the_shared_codes_and_scales_are_pinned():
    assert {code.value for code in ReasonCode} == {
        "deal_breaker", "excluded_role_family", "excluded_stack", "below_match_threshold",
        "region_restricted", "not_eligible", "required_language", "ad_language", "below_salary_floor",
        "below_day_rate_floor",
        "excluded_seniority", "excluded_contract_type", "blacklisted", "already_applied", "already_rejected",
        "duplicate", "probably_closed", "closed", "below_min_verification", "reserved_category",
        "no_query_match", "other_family", "needs_stack", "work_mode", "outside_locations", "too_old",
        "ad_language_foreign", "required_language_unknown", "sources_disagree", "region_unrecognised",
        "hires_in_country",
        "hybrid_option", "office_option", "family_unclear", "work_mode_unknown", "location_unknown",
        "ad_text_unavailable", "pay_not_compared", "below_floor_at_entry", "reserved_category_unknown",
        "evergreen", "italian_likely_required", "may_not_comply", "asks_candidate_to_pay",
        "applied_same_role_elsewhere", "rejected_before", "whitelisted", "possible_duplicate",
        "possible_duplicate_agency", "practical_requirement", "timezone_overlap_low",
    }  # fmt: skip
    assert get_args(Seniority) == (
        "intern", "entry", "junior", "mid", "senior", "lead", "manager", "director", "executive",
    )  # fmt: skip
    assert set(get_args(ContractType)) == {
        "permanent", "fixed_term", "apprenticeship", "agency_temp", "internship", "freelance_vat",
        "collaboration", "on_call", "seasonal", "employee",
    }  # fmt: skip
