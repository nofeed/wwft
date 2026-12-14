import pytest
from support.labelled import PUBLIC, job_of, load
from support.rules import floors, judge, rules

from wwft.contracts import SearchFilters
from wwft.extraction import extract
from wwft.extraction.models import (
    Contract,
    Extraction,
    Inferred,
    Quoted,
    Salary,
    Skill,
    SpokenLanguage,
    Stated,
)
from wwft.packs import all_families, load_packs
from wwft.settings import SettingError, current, set_setting

EUR = {"amount": 45000, "currency": "EUR"}
SALARY_FLOOR = rules(floors=floors(salary=EUR))


def _pay(low, high, **changes):
    fields = {"quote": "RAL", "confidence": 0.9, "min": low, "max": high, "currency": "EUR", "period": "year"}
    return Salary(**(fields | {"pay_basis": "employee_gross"} | changes))


def _stated(value, quote="x"):
    return Stated(value=value, quote=quote, confidence=0.9)


def _job(description="Annuncio.", **extraction):
    return {"description": description, "extraction": Extraction(**extraction)}


def _check(check, job):
    """(set-aside text or None, flag texts) for one lane F check."""
    flags = []
    reason = check(job, flags)
    return (reason.general() if reason else None), [flag.general() for flag in flags]


@pytest.mark.parametrize(
    ("low", "high", "verdict"),
    [
        (30000, 40000, ("below your salary floor", [])),
        (40000, 50000, (None, ["starts below your floor, the top of the range does not"])),
        (45000, 60000, (None, [])),
        (None, 40000, ("below your salary floor", [])),
        (40000, None, (None, ["starts below your floor, the top of the range does not"])),
    ],
)
def test_only_an_upper_figure_below_the_floor_sets_a_job_aside(low, high, verdict):
    assert _check(SALARY_FLOOR.pay, _job(salary=_pay(low, high))) == verdict


def test_the_floor_allows_its_tolerance():
    near = _job(salary=_pay(43000, 44000))
    assert _check(SALARY_FLOOR.pay, near)[0] == "below your salary floor"
    tolerant = rules(floors=floors(salary=EUR, tolerance_pct=5))
    assert _check(tolerant.pay, near) == (None, [])


def test_the_reason_quotes_the_pay_as_the_ad_states_it():
    reason = SALARY_FLOOR.pay(_job(salary=_pay(30000, 40000, quote="RAL 30-40k")), [])
    assert reason.render() == 'below your salary floor: "RAL 30-40k"'


def test_an_assumed_gross_figure_is_compared_and_says_so():
    assumed = _job(salary=_pay(30000, 40000, pay_basis_assumed=True))
    expected = "below your salary floor (assumed gross, the Italian convention)"
    assert _check(SALARY_FLOOR.pay, assumed) == (expected, [])
    off = rules(floors=floors(salary=EUR, assume_gross=False))
    assert _check(off.pay, assumed) == (None, ["pay not compared with your floor: gross or net not stated"])


PART_TIME = _stated("part_time", "part time")
MARKED = {"part_time_pay": Quoted(quote="riparametrata", confidence=0.85)}


def test_a_part_time_ads_ral_is_its_full_time_equivalent():
    job = _job(salary=_pay(25000, 28000), working_time=PART_TIME)
    assert _check(SALARY_FLOOR.pay, job) == (
        "below your salary floor (a part-time ad's RAL, read as full time)",
        [],
    )


def test_part_time_pay_is_never_compared_with_the_full_time_floor_as_it_is():
    job = _job(salary=_pay(25000, 28000, **MARKED), working_time=PART_TIME)
    why = "part-time with no weekly hours; set part_time_floor to compare it"
    assert _check(SALARY_FLOOR.pay, job) == (None, [f"pay not compared with your floor: {why}"])


def test_part_time_pay_is_compared_with_the_part_time_floor():
    job = _job(salary=_pay(25000, 28000, **MARKED), working_time=PART_TIME)
    part = rules(floors=floors(salary=EUR, part_time={"amount": 30000, "currency": "EUR"}))
    assert _check(part.pay, job) == ("below your salary floor (part-time, against your part_time_floor)", [])


def test_part_time_pay_with_weekly_hours_is_pro_rated_to_full_time():
    hours = _stated(20.0, "20 ore settimanali")
    below = _job(salary=_pay(18000, 20000, **MARKED), working_time=PART_TIME, hours_per_week=hours)
    expected = "below your salary floor (pro-rated to full time from 20 hours a week)"
    assert _check(SALARY_FLOOR.pay, below) == (expected, [])
    above = _job(salary=_pay(25000, 28000, **MARKED), working_time=PART_TIME, hours_per_week=hours)
    assert _check(SALARY_FLOOR.pay, above) == (None, [])


def _labelled(record_id):
    (record,) = [r for r in load(PUBLIC) if r["id"] == record_id]
    job = job_of(record)
    return job | {"extraction": extract(job)}


def test_a_labelled_part_time_ral_is_compared_as_full_time():
    job = _labelled("workable-775517C7C2")  # "RAL 35-38k", part time 24h
    floor = rules(floors=floors(salary={"amount": 36000, "currency": "EUR"}))
    note = "starts below your floor, the top of the range does not (a part-time ad's RAL, read as full time)"
    assert _check(floor.pay, job) == (None, [note])


def test_a_labelled_ral_riparametrata_on_its_hours_is_part_time_pay():
    job = _labelled("workable-CBA3280ECE")  # "RAL pari a €12.810 (riparametrata sulle 21 ore settimanali)"
    assert job["extraction"].salary.part_time_pay.quote == "riparametrata"
    full = rules(floors=floors(salary={"amount": 30000, "currency": "EUR"}))
    expected = "below your salary floor (pro-rated to full time from 21 hours a week)"
    assert _check(full.pay, job) == (expected, [])
    part = rules(floors=floors(salary=EUR, part_time={"amount": 12000, "currency": "EUR"}))
    assert _check(part.pay, job) == (None, [])


DAY_RATE = _pay(250, 280, period="day", pay_basis="day_rate", quote="€250-280/giorno")


def test_a_day_rate_is_compared_only_with_the_day_rate_floor():
    job = _job(salary=DAY_RATE)
    day = rules(floors=floors(salary=EUR, day_rate={"amount": 300, "currency": "EUR"}))
    assert _check(day.pay, job) == ("below your day rate floor", [])
    assert _check(SALARY_FLOOR.pay, job) == (None, [])
    assert _check(rules(floors=floors(day_rate={"amount": 250, "currency": "EUR"})).pay, job) == (None, [])


@pytest.mark.parametrize(
    "extraction",
    [
        {"salary": _pay(30000, 40000, pay_basis="freelance_fee")},
        {
            "salary": _pay(30000, 40000, pay_basis_assumed=True),
            "contract_type": [Contract(value="freelance_vat", quote="P.IVA", confidence=0.9)],
        },
    ],
)
def test_an_annual_piva_fee_is_shown_but_never_compared(extraction):
    why = "a P.IVA fee, never compared with a salary floor"
    assert _check(SALARY_FLOOR.pay, _job(**extraction)) == (
        None,
        [f"pay not compared with your floor: {why}"],
    )


@pytest.mark.parametrize(
    ("pay", "why"),
    [
        (_pay(1500, 1800, period="month", pay_basis="employee_net"), "net pay"),
        (_pay(10, 12, period="hour", pay_basis="hourly"), "hourly pay with no weekly hours"),
        (_pay(2000, 2500, period="month"), "monthly pay with no number of payments a year"),
        (_pay(30000, 40000, pay_basis=None), "gross or net not stated"),
        (_pay(30000, 40000, includes_variable=True), "includes variable pay"),
        (_pay(30000, 40000, currency="USD"), "pay in USD, your floor in EUR"),
    ],
)
def test_pay_on_another_basis_is_flagged_not_compared(pay, why):
    assert _check(SALARY_FLOOR.pay, _job(salary=pay)) == (None, [f"pay not compared with your floor: {why}"])


def test_monthly_pay_with_stated_payments_and_hourly_pay_with_stated_hours_are_annualised():
    monthly = _pay(3000, 3500, period="month", payments_per_year=_stated(14, "14 mensilità"))
    assert _check(SALARY_FLOOR.pay, _job(salary=monthly)) == (
        None,
        ["starts below your floor, the top of the range does not (annualised over 14 payments)"],
    )
    hourly = _job(salary=_pay(15, 18, period="hour", pay_basis="hourly"), hours_per_week=_stated(40.0))
    expected = "below your salary floor (annualised from 40 hours a week)"
    assert _check(SALARY_FLOOR.pay, hourly) == (expected, [])


def test_pay_with_no_ad_text_or_no_floor_is_left_alone():
    assert _check(SALARY_FLOOR.pay, _job("", salary=_pay(30000, 40000))) == (None, [])
    assert _check(rules().pay, _job(salary=_pay(30000, 40000))) == (None, [])
    assert _check(SALARY_FLOOR.pay, _job()) == (None, [])


def _contracts(*values):
    return [Contract(value=value, quote=value, confidence=0.9) for value in values]


def test_a_contract_filter_sets_aside_only_when_every_offered_contract_is_excluded():
    both = _job(contract_type=_contracts("employee", "freelance_vat"))
    no_vat = rules(excluded_contract_types=frozenset({"freelance_vat"}))
    assert _check(no_vat.contract, both) == (None, [])
    neither = rules(excluded_contract_types=frozenset({"freelance_vat", "employee"}))
    assert _check(neither.contract, both) == ("contract employee or freelance_vat, which you excluded", [])
    assert _check(no_vat.contract, _job()) == (None, [])


def test_an_unmeasured_contract_value_only_flags():
    agency = rules(excluded_contract_types=frozenset({"agency_temp"}))
    job = _job(contract_type=_contracts("agency_temp"))
    assert _check(agency.contract, job) == (None, ["contract agency_temp, which you excluded"])


def test_excluded_seniority_acts_on_the_stated_level_only():
    no_senior = rules(excluded_seniority=frozenset({"senior", "manager"}))
    stated = _job(seniority_stated=_stated("senior", "Senior"))
    assert _check(no_senior.seniority, stated) == ("senior level, which you excluded", [])
    inferred = _job(seniority_inferred=Inferred(value="senior", quotes=["10 anni"], confidence=0.7))
    assert _check(no_senior.seniority, inferred) == (None, [])
    assert _check(no_senior.seniority, stated | {"description": ""}) == (None, [])
    manager = _job(seniority_stated=_stated("manager", "Quadro"))
    assert _check(no_senior.seniority, manager) == (None, ["manager level, which you excluded"])


def _spoken(language, required="required", level=None):
    return SpokenLanguage(quote=language, confidence=0.9, language=language, level=level, required=required)


def test_a_required_language_you_lack_sets_a_job_aside_and_a_maybe_required_one_flags():
    mine = rules(spoken={"it": "native", "en": "B2"})
    assert _check(mine.languages, _job(spoken_languages=[_spoken("de")])) == ("requires de", [])
    assert _check(mine.languages, _job(spoken_languages=[_spoken("en", level="C1")])) == (
        "requires en C1",
        [],
    )
    assert _check(mine.languages, _job(spoken_languages=[_spoken("en", level="B2")])) == (None, [])
    maybe = _job(spoken_languages=[_spoken("de", required="unknown")])
    assert _check(mine.languages, maybe) == (None, ["may require de"])
    assert _check(rules().languages, _job(spoken_languages=[_spoken("de")])) == (None, [])


def test_an_ad_in_a_language_you_dont_speak_flags_and_a_hidden_one_is_set_aside():
    german = _job(ad_language=_stated("DE"))
    assert _check(rules(spoken={"it": "native"}).languages, german) == (None, ["ad in de"])
    hidden = rules(hidden_ad_languages=frozenset({"de"}))
    assert _check(hidden.languages, german) == ("ad in de, which you hide", [])


def _stack(*ids):
    return [Skill(id=i, name=i, quote=i, confidence=0.9, requirement="required") for i in ids]


def test_a_tech_role_whose_whole_primary_stack_you_excluded_is_set_aside():
    no_go = rules(excluded_stack=frozenset({"go"}))
    assert _check(no_go.stack, _job(primary_stack=_stack("go"))) == ("main stack Go, which you excluded", [])
    assert _check(no_go.stack, _job(primary_stack=_stack("go", "ruby"))) == (None, [])


def test_a_go_backend_job_is_set_aside_for_a_rails_profile_excluding_go():
    job = {"title": "Backend Engineer (Go)", "company": "Acme", "description": "We build services in Go."}
    no_go = rules(excluded_stack=frozenset({"go"}))
    assert _check(no_go.stack, job | {"extraction": extract(job)})[0] == "main stack Go, which you excluded"


def test_a_title_only_in_excluded_families_is_set_aside():
    families = all_families(load_packs(["it"]))
    excluded = judge(SearchFilters(), families=families, rules=rules(excluded_families=["sales"]))
    assert _check(excluded._family, {"title": "Sales Account Executive"}) == (
        "a role family you excluded",
        [],
    )
    assert _check(excluded._family, {"title": "Backend Engineer"}) == (None, [])


def test_on_the_labelled_set_only_stated_pay_below_the_floor_sets_a_job_aside():
    floor = rules(floors=floors(salary={"amount": 40000, "currency": "EUR"}))
    aside = []
    for record in load(PUBLIC):
        job = job_of(record)
        if floor.pay(job | {"extraction": extract(job)}, []):
            aside.append(record)
    for record in aside:
        label = record["labels"]["salary"]["value"]
        assert label != "unknown", record["id"]
        top = label["max"] or label["min"]
        assert label["period"] != "year" or top < 40000, record["id"]
    assert aside


@pytest.mark.parametrize("entry", ["React", "Golang typo"])
def test_excluded_primary_stack_refuses_what_no_main_stack_names(store, entry):
    with pytest.raises(SettingError, match="excluded_primary_stack: .* is not a language or platform"):
        set_setting(store, "excluded_primary_stack", ["Go", entry], "user")
    set_setting(store, "excluded_primary_stack", ["Go", "PHP"], "user")
    assert current(store.conn, "excluded_primary_stack") == ["go", "php"]
