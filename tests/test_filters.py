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
from wwft.hard_filters import Rules
from wwft.packs import all_families, load_packs
from wwft.pay import ECB_SNAPSHOT, convert
from wwft.settings import SettingError, current, parse_text, set_setting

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
        (40000, None, (None, ["starts below your floor, no upper figure stated"])),
    ],
)
def test_only_an_upper_figure_below_the_floor_sets_a_job_aside(low, high, verdict):
    assert _check(SALARY_FLOOR.pay, _job(salary=_pay(low, high))) == verdict


def test_the_floor_allows_its_tolerance():
    near = _job(salary=_pay(43000, 44000))
    assert _check(SALARY_FLOOR.pay, near)[0] == "below your salary floor"
    tolerant = rules(floors=floors(salary=EUR, tolerance_pct=5))
    assert _check(tolerant.pay, near) == (None, [])


def test_a_top_exactly_at_the_floor_after_its_tolerance_passes():
    tolerant = rules(floors=floors(salary={"amount": 30000, "currency": "EUR"}, tolerance_pct=18))
    assert _check(tolerant.pay, _job(salary=_pay(24600, 24600))) == (None, [])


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
    flag = "below your salary floor (part-time, against your part_time_floor)"
    assert _check(part.pay, job) == (None, [flag])


def test_part_time_pay_with_weekly_hours_is_pro_rated_to_full_time():
    hours = _stated(20.0, "20 ore settimanali")
    below = _job(salary=_pay(18000, 20000, **MARKED), working_time=PART_TIME, hours_per_week=hours)
    expected = "below your salary floor (pro-rated to full time from 20 hours a week)"
    assert _check(SALARY_FLOOR.pay, below) == (None, [expected])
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
    assert job["extraction"].salary.part_time_pay.quote == "riparametrata sulle 21 ore"
    full = rules(floors=floors(salary={"amount": 30000, "currency": "EUR"}))
    expected = "below your salary floor (pro-rated to full time from 21 hours a week)"
    assert _check(full.pay, job) == (None, [expected])
    part = rules(floors=floors(salary=EUR, part_time={"amount": 12000, "currency": "EUR"}))
    assert _check(part.pay, job) == (None, [])


DAY_RATE = _pay(250, 280, period="day", pay_basis="day_rate", quote="€250-280/giorno")


def test_a_day_rate_is_compared_only_with_the_day_rate_floor():
    job = _job(salary=DAY_RATE)
    day = rules(floors=floors(salary=EUR, day_rate={"amount": 300, "currency": "EUR"}))
    assert _check(day.pay, job) == ("below your day rate floor", [])
    assert _check(SALARY_FLOOR.pay, job) == (None, [])
    assert _check(rules(floors=floors(day_rate={"amount": 250, "currency": "EUR"})).pay, job) == (None, [])
    either = _job(salary=DAY_RATE, contract_type=_contracts("employee", "freelance_vat"))
    assert _check(day.pay, either) == ("below your day rate floor", [])
    collaboration = _job(salary=DAY_RATE, contract_type=_contracts("collaboration"))
    assert _check(day.pay, collaboration) == ("below your day rate floor", [])


@pytest.mark.parametrize(
    ("pay", "why"),
    [
        (DAY_RATE, "an employee's day wage, never compared with a day rate floor"),
        (DAY_RATE.model_copy(update={"includes_variable": True}), "includes variable pay"),
        (DAY_RATE.model_copy(update={"doubtful": True}), "the amount or its unit is unclear"),
    ],
)
def test_a_day_rate_on_an_employee_contract_or_unclear_is_not_compared(pay, why):
    day = rules(floors=floors(day_rate={"amount": 300, "currency": "EUR"}))
    contracts = _contracts("seasonal") if why.startswith("an employee") else []
    job = _job(salary=pay, contract_type=contracts)
    assert _check(day.pay, job) == (None, [f"pay not compared with your floor: {why}"])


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
        (_pay(800, 800, period="month", pay_basis="stipend"), "a stipend"),
        (_pay(30000, 40000, currency="AED"), "pay in AED, your floor in EUR, and no rate between them"),
    ],
)
def test_pay_on_another_basis_is_flagged_not_compared(pay, why):
    assert _check(SALARY_FLOOR.pay, _job(salary=pay)) == (None, [f"pay not compared with your floor: {why}"])


def test_a_floor_in_another_currency_is_converted_at_the_dated_rates_and_only_flags():
    rates = {"as_of": "2026-12-16", "per_eur": {"CHF": 0.9}}
    day_floor = {"amount": 300, "currency": "EUR"}
    floor = rules(floors=floors(salary=EUR, day_rate=day_floor, rates=rates))
    note = "your floor 45000 EUR is 40500 CHF at the rates of 2026-12-16"
    assert _check(floor.pay, _job(salary=_pay(38000, 40000, currency="CHF"))) == (
        None,
        [f"below your salary floor ({note})"],
    )
    assert _check(floor.pay, _job(salary=_pay(41000, 50000, currency="CHF"))) == (None, [])
    day = _job(salary=DAY_RATE.model_copy(update={"currency": "CHF", "min": 200, "max": 250}))
    note = "your floor 300 EUR is 270 CHF at the rates of 2026-12-16"
    assert _check(floor.pay, day) == (None, [f"below your day rate floor ({note})"])


def test_rates_convert_between_any_two_currencies_and_euro_is_always_one():
    rates = {"as_of": "2026-12-16", "per_eur": {"CHF": 0.9, "USD": 1.1, "EUR": 2.0}}
    assert convert(rates, 90, "CHF", "USD") == pytest.approx(110)
    assert convert(rates, 100, "EUR", "USD") == pytest.approx(110)
    chf_floor = rules(floors=floors(salary={"amount": 45000, "currency": "CHF"}, rates=rates))
    note = "your floor 45000 CHF is 55000 USD at the rates of 2026-12-16"
    assert _check(chf_floor.pay, _job(salary=_pay(50000, 52000, currency="USD"))) == (
        None,
        [f"below your salary floor ({note})"],
    )


def test_your_own_rates_reach_the_pay_comparison(store):
    set_setting(store, "currency.rates", parse_text("currency.rates", "2026-12-01  chf=0.5"), "user")
    loaded = Rules.load(store.conn, SearchFilters(salary_min=40000, currency="EUR"))
    assert loaded.floors.rates == {"as_of": "2026-12-01", "per_eur": {"CHF": 0.5}}
    assert _check(loaded.pay, _job(salary=_pay(19000, 19500, currency="CHF")))[1] == [
        "below your salary floor (your floor 40000 EUR is 20000 CHF at the rates of 2026-12-01)"
    ]


@pytest.mark.parametrize("rate", ["inf", "nan", "0", "-1"])
def test_a_rate_must_be_a_positive_finite_number(store, rate):
    with pytest.raises(SettingError, match="invalid value for currency.rates"):
        set_setting(store, "currency.rates", parse_text("currency.rates", f"2026-12-01 CHF={rate}"), "user")


def test_pay_with_no_currency_is_not_compared_with_a_floor(store):
    assert _check(SALARY_FLOOR.pay, _job(salary=_pay(30000, 40000, currency=None)))[1] == [
        "pay not compared with your floor: pay in no currency, your floor in EUR"
    ]


def test_the_default_rates_are_the_shipped_ecb_snapshot(store):
    assert current(store.conn, "currency.rates") == ECB_SNAPSHOT
    assert convert(ECB_SNAPSHOT, 100, "EUR", "EUR") == 100


def test_rates_are_set_as_a_date_and_units_per_euro(store):
    set_setting(store, "currency.rates", parse_text("currency.rates", "2026-12-01 CHF=0.95, USD=1.1"), "user")
    assert current(store.conn, "currency.rates") == {
        "as_of": "2026-12-01",
        "per_eur": {"CHF": 0.95, "USD": 1.1},
    }
    with pytest.raises(SettingError, match="units per euro"):
        parse_text("currency.rates", "2026-12-01 CHF")
    with pytest.raises(SettingError, match="invalid value for currency.rates"):
        set_setting(store, "currency.rates", parse_text("currency.rates", "yesterday CHF=0.95"), "user")
    spaced = parse_text("currency.rates", "2026-12-01 chf = 0.95 usd=1.1")
    assert spaced["per_eur"] == {"CHF": 0.95, "USD": 1.1}
    with pytest.raises(SettingError, match="give each name once"):
        parse_text("currency.rates", "2026-12-01 CHF=0.95, chf=0.9")
    with pytest.raises(SettingError, match="EUR is always 1"):
        with_euro = {"as_of": "2026-12-01", "per_eur": {"EUR": 1, "CHF": 0.9}}
        set_setting(store, "currency.rates", with_euro, "user")


def test_monthly_pay_with_stated_payments_and_hourly_pay_with_stated_hours_are_annualised():
    monthly = _pay(3000, 3500, period="month", payments_per_year=_stated(14, "14 mensilità"))
    assert _check(SALARY_FLOOR.pay, _job(salary=monthly)) == (
        None,
        ["starts below your floor, the top of the range does not (annualised over 14 payments)"],
    )
    hourly = _job(salary=_pay(15, 18, period="hour", pay_basis="hourly"), hours_per_week=_stated(40.0))
    expected = "below your salary floor (annualised from 40 hours a week)"
    assert _check(SALARY_FLOOR.pay, hourly) == (None, [expected])
    edge = _job(salary=_pay(21.64, 21.64, period="hour", pay_basis="hourly"), hours_per_week=_stated(40.0))
    assert _check(SALARY_FLOOR.pay, edge) == (None, [])  # 21.64 x 40 x 52 = 45,011


def test_a_below_floor_figure_read_through_payments_hours_or_part_time_wording_only_flags():
    monthly = _pay(2000, 2500, period="month", payments_per_year=_stated(13, "13 mensilità"))
    flag = "below your salary floor (annualised over 13 payments)"
    assert _check(SALARY_FLOOR.pay, _job(salary=monthly)) == (None, [flag])


def test_weekly_hours_under_full_time_make_an_ad_part_time_even_without_the_words():
    ral = _job(salary=_pay(30000, 30000), hours_per_week=_stated(20.0, "20 ore settimanali"))
    floor = rules(floors=floors(salary={"amount": 40000, "currency": "EUR"}))
    expected = "below your salary floor (a part-time ad's RAL, read as full time)"
    assert _check(floor.pay, ral) == (expected, [])
    marked = _job(salary=_pay(25000, 28000, **MARKED), hours_per_week=_stated(30.0, "30 ore"))
    pro_rated = "below your salary floor (pro-rated to full time from 30 hours a week)"
    assert _check(SALARY_FLOOR.pay, marked) == (None, [pro_rated])  # 28000 x 40/30 = 37,333


def test_a_ral_scaled_to_a_full_time_week_is_compared_as_it_is():
    ad = "Contratto part time 20 ore settimanali. RAL 30.000 € lordi{}."
    for text in (ad.format(", riparametrata sulle 40 ore"), ad.format("")):
        job = {"title": "Impiegato", "company": "Acme", "description": text}
        assert _check(SALARY_FLOOR.pay, job | {"extraction": extract(job)})[0], text


def test_forty_or_more_stated_hours_are_full_time_even_when_the_ad_says_part_time():
    job = _job(salary=_pay(40000, 40000), working_time=PART_TIME, hours_per_week=_stated(50.0, "50 ore"))
    assert _check(SALARY_FLOOR.pay, job) == ("below your salary floor (for 50 hours a week)", [])


def test_a_yearly_ral_for_a_week_over_full_time_is_compared_as_stated():
    job = _job(salary=_pay(38000, 40000), hours_per_week=_stated(45.0, "45 ore"))
    assert _check(SALARY_FLOOR.pay, job) == ("below your salary floor (for 45 hours a week)", [])
    full_time = _job(salary=_pay(38000, 40000), hours_per_week=_stated(40.0, "40 ore"))
    assert _check(SALARY_FLOOR.pay, full_time) == ("below your salary floor", [])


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
    expected = 'contract employee or freelance_vat, which you excluded: "employee; freelance_vat"'
    assert neither.contract(both, []).render() == expected
    assert _check(no_vat.contract, _job()) == (None, [])


def test_an_unmeasured_contract_value_only_flags():
    agency = rules(excluded_contract_types=frozenset({"agency_temp"}))
    job = _job(contract_type=_contracts("agency_temp"))
    assert _check(agency.contract, job) == (None, ["contract agency_temp, which you excluded"])
    both = rules(excluded_contract_types=frozenset({"agency_temp", "permanent"}))
    mixed = _job(contract_type=_contracts("agency_temp", "permanent"))
    assert _check(both.contract, mixed) == (None, ["contract agency_temp or permanent, which you excluded"])
    # permanent is below 95% precision in the Italian part (T11), so excluding it alone only flags too.
    no_permanent = rules(excluded_contract_types=frozenset({"permanent"}))
    permanent = _job(contract_type=_contracts("permanent"))
    assert _check(no_permanent.contract, permanent) == (None, ["contract permanent, which you excluded"])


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


def test_only_a_language_required_in_words_that_you_lack_sets_a_job_aside():
    mine = rules(spoken={"it": "native", "en": "B2"})
    assert _check(mine.languages, _job(spoken_languages=[_spoken("German")])) == ("requires German", [])
    above = _job(spoken_languages=[_spoken("English", level="C1")])
    assert _check(mine.languages, above) == (None, ["requires English C1, above your level"])
    assert _check(mine.languages, _job(spoken_languages=[_spoken("English", level="B2")])) == (None, [])
    maybe = _job(spoken_languages=[_spoken("German", required="unknown")])
    assert _check(mine.languages, maybe) == (None, ["may require German"])
    assert _check(mine.languages, _job("", spoken_languages=[_spoken("German")])) == (None, [])
    spoken_maybe = _job(spoken_languages=[_spoken("English", required="unknown")])
    assert _check(mine.languages, spoken_maybe) == (None, [])
    assert _check(rules().languages, _job(spoken_languages=[_spoken("German")])) == (None, [])


@pytest.mark.parametrize(
    ("text", "spoken", "verdict"),
    [
        ("Inglese o tedesco fluente.", {"en": "C1"}, (None, ["may require German"])),
        ("Native or non-native English speakers welcome.", {"en": "B2"}, (None, [])),
        (
            "Per importante cliente italiano ottimo sviluppatore Java.",
            {"en": "C1"},
            (None, ["may require Italian"]),
        ),
        (
            "Conoscenza dell'inglese richiesta con ottima autonomia.",
            {"en": "B2"},
            (None, ["requires English C1, above your level"]),
        ),
        ("Fluent German required.", {"en": "C1"}, ("requires German", [])),
    ],
)
def test_the_language_rule_on_ad_wording(text, spoken, verdict):
    job = _job(text, spoken_languages=extract({"title": "Engineer", "description": text}).spoken_languages)
    assert _check(rules(spoken=spoken).languages, job) == verdict


def test_an_ad_in_a_language_you_dont_speak_flags_and_a_hidden_one_is_set_aside():
    german = _job(ad_language=_stated("DE"))
    assert _check(rules(spoken={"it": "native"}).languages, german) == (None, ["ad in de"])
    assert _check(rules(spoken={"de": "C1"}).languages, german) == (None, [])
    hidden = rules(hidden_ad_languages=frozenset({"de"}))
    assert _check(hidden.hidden_language, german) == ("ad in de, which you hide", [])


def test_every_language_you_lack_is_named_in_the_one_reason():
    text = "Fluent German required. Fluent French required."
    job = _job(text, spoken_languages=extract({"title": "Engineer", "description": text}).spoken_languages)
    assert _check(rules(spoken={"en": "C1"}).languages, job) == ("requires German and French", [])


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
    assert _check(excluded._family, {"title": "Impiegata amministrativa commerciale"}) == (None, [])
    no_it = judge(SearchFilters(), families=families, rules=rules(excluded_families=["it"]))
    assert _check(no_it._family, {"title": "Backend Engineer"}) == ("a role family you excluded", [])


# Labelled yearly gross pay below a 40,000 floor that is still shown, and why.
DOUBTFUL = "pay not compared with your floor: the amount or its unit is unclear"
SHOWN_BELOW = {
    "greenhouse-8288872": DOUBTFUL,
    "greenhouse-8353453": DOUBTFUL,
    "workable-05DD1B8CC2": DOUBTFUL,
    "workable-281542E398": DOUBTFUL,
    "workable-4C19BB782C": DOUBTFUL,
    "workable-610BA4C107": DOUBTFUL,
    "workable-E569C9869C": DOUBTFUL,
    "workable-FCA859A209": DOUBTFUL,
    "workable-BA87FC0ADB": "starts below your floor, no upper figure stated",
    "workable-CBA3280ECE": "below your salary floor (pro-rated to full time from 21 hours a week)",
}


def test_on_the_labelled_set_only_stated_pay_below_the_floor_sets_a_job_aside():
    """Known limit (labelled README): a figure read as doubtful from its size is flagged, never compared."""
    floor = rules(floors=floors(salary={"amount": 40000, "currency": "EUR"}))
    shown_below = {}
    for record in load(PUBLIC):
        job = job_of(record)
        flags = []
        aside = floor.pay(job | {"extraction": extract(job)}, flags)
        label = record["labels"]["salary"]["value"]
        if aside:
            assert label != "unknown", record["id"]
            assert label["period"] != "year" or (label["max"] or label["min"]) < 40000, record["id"]
        gross = label != "unknown" and (label["pay_basis"] == "employee_gross" or label["ral"])
        yearly = gross and label["period"] == "year" and label["currency"] == "EUR"
        if not aside and yearly and (label["max"] or label["min"]) < 40000:
            shown_below[record["id"]] = "; ".join(flag.general() for flag in flags)
    assert shown_below == SHOWN_BELOW


@pytest.mark.parametrize("entry", ["React", "Golang typo"])
def test_excluded_primary_stack_refuses_what_no_main_stack_names(store, entry):
    with pytest.raises(SettingError, match="excluded_primary_stack: .* is not a language or platform"):
        set_setting(store, "excluded_primary_stack", ["Go", entry], "user")
    set_setting(store, "excluded_primary_stack", ["Go", "PHP"], "user")
    assert current(store.conn, "excluded_primary_stack") == ["go", "php"]


def test_every_lane_f_setting_reaches_the_rules(store):
    saved = {
        "part_time_floor": "24000 eur",
        "day_rate_floor": "300 eur",
        "salary.floor_tolerance_pct": "5",
        "salary.assume_gross_annual": "off",
        "excluded_seniority": "intern, director",
        "excluded_contract_type": "internship, agency_temp",
        "excluded_primary_stack": "Go, PHP",
        "excluded_families": "sales",
        "spoken_languages": "it native, en B2",
        "filters.hide_ad_languages": "de",
    }
    for name, text in saved.items():
        set_setting(store, name, parse_text(name, text), "user")
    assert Rules.load(store.conn, SearchFilters(salary_min=40000)) == rules(
        floors=floors(
            salary={"amount": 40000, "currency": "EUR"},
            part_time={"amount": 24000, "currency": "EUR"},
            day_rate={"amount": 300, "currency": "EUR"},
            tolerance_pct=5.0,
            assume_gross=False,
        ),
        excluded_seniority=frozenset({"intern", "director"}),
        excluded_contract_types=frozenset({"internship", "agency_temp"}),
        excluded_stack=frozenset({"go", "php"}),
        excluded_families=["sales"],
        spoken={"it": "native", "en": "B2"},
        hidden_ad_languages=frozenset({"de"}),
    )
