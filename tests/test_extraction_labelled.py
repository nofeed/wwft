from collections import Counter
from typing import get_args

import pytest
from support.labelled import PUBLIC, SCALARS, UNSTATED, evaluate, job_of, load, report

from wwft.extraction import extract, listing_text
from wwft.extraction.models import ContractType
from wwft.hard_filters import MEASURED_CONTRACT_TYPES, MEASURED_SENIORITY

# field: (precision target, recall floor, fewest said, fewest labelled). The floor sits below the measured
# recall so a field that goes silent fails, not a tuning step.
TARGETS = {
    "salary": (0.95, 0.9, 70, 70),
    "pay_basis": (0.95, 0.85, 60, 70),
    "seniority_stated": (0.95, 0.9, 40, 40),
    "contract_type": (0.95, 0.85, 60, 60),
    "spoken_languages.level": (0.95, 0.85, 40, 45),  # measured 100% and 90% (T8)
    "practical": (0.95, 0.8, 25, 30),
    "certificates": (0.95, 0.5, 5, 8),
}
# A contract value is measured once the set labels this many (R2); below it, filters on it only flag.
CONTRACT_VALUE_MINIMUM = 5
MEAN_MILLISECONDS = 250
REQUIRED_LANGUAGE_PRECISION = 0.9  # the pass bar; measured 92%
REQUIRED_LANGUAGE_MINIMUM = 30
MEASURED_PRECISION = 0.95  # "measured" (13 Dec): at least 95% precision
# Pass bar 11: 5 reserved and 5 open-also ads. Open-also is below it, so reserved_category is not measured
# and the reserved set-aside ships as a flag (R2).
RESERVED_MINIMUM = 5
# Pass bar 11: 5 evergreen Italian ads. Below it, filters.hide_evergreen only flags (R2).
EVERGREEN_MINIMUM = 5
EVERGREEN_SAID = 4  # the public set's labels today: a quieter extractor fails
# Reported only: skills.requirement has no pass bar; payments a year and target pay have too few examples to
# measure.
REPORTED_ONLY = (
    "working_time",
    "payments_per_year",
    "target_pay",
    "spoken_languages.marker",
    "skills.requirement",
    "skills.required",
)


# Only the public set: the private Adzuna file is an owner-only fixture for field mapping, not a pass bar.
@pytest.fixture(scope="module")
def scored():
    records = load(PUBLIC)
    return PUBLIC.name, records, *evaluate(records)


def test_report_and_targets(scored, capsys):
    name, _, counts, milliseconds = scored
    with capsys.disabled():
        print("\n" + report(name, counts, milliseconds))
    for field, (target, recall_floor, said, labelled) in TARGETS.items():
        c = counts[field]
        assert c.said >= said and c.labelled >= labelled, f"{field} said {c.said} of {c.labelled} on {name}"
        assert c.precision >= target, f"{field} precision {c.precision:.0%} on {name}"
        assert c.recall >= recall_floor, f"{field} recall {c.recall:.0%} on {name}"
    assert all(field in counts for field in REPORTED_ONLY)


def test_a_required_language_is_right_nine_times_in_ten(scored):
    c = scored[2]["spoken_languages.required"]
    assert c.said >= REQUIRED_LANGUAGE_MINIMUM and c.labelled >= REQUIRED_LANGUAGE_MINIMUM
    assert c.precision >= REQUIRED_LANGUAGE_PRECISION, f"precision {c.precision:.0%}"


def test_reserved_category_is_right_when_said(scored):
    _, records, counts, _ = scored
    kinds = Counter(r["labels"].get("reserved_category", UNSTATED)["value"] for r in records)
    italian = Counter(
        r["labels"].get("reserved_category", UNSTATED)["value"]
        for r in records
        if r["labels"]["ad_language"]["value"] == "IT"
    )
    assert kinds["l68"] + kinds["l68_art1"] + kinds["l68_art18"] >= RESERVED_MINIMUM
    assert italian["open_also"] < RESERVED_MINIMUM, "open-also is measured now: the set-aside can act (R2)"
    assert counts["reserved_category"].precision >= MEASURED_PRECISION


def test_evergreen_is_right_when_said(scored):
    _, records, counts, _ = scored
    italian = sum("evergreen" in r["labels"] for r in records if r["labels"]["ad_language"]["value"] == "IT")
    assert italian < EVERGREEN_MINIMUM, "evergreen is measured now: filters.hide_evergreen can set aside (R2)"
    assert counts["evergreen"].said >= EVERGREEN_SAID
    assert counts["evergreen"].precision >= MEASURED_PRECISION


def test_no_value_without_its_quote_in_the_listing(scored):
    _, records, *_ = scored
    quoted = 0
    for record in records:
        job = job_of(record)
        text = listing_text(job)
        quotes = extract(job).quotes()
        assert all(quote in text for quote in quotes), record["id"]
        quoted += len(quotes)
    assert quoted > len(records)


def test_extraction_takes_milliseconds_per_listing(scored, capsys):
    milliseconds = scored[3]
    with capsys.disabled():
        print(f"\n{scored[0]}: {milliseconds:.1f} ms per listing")
    assert milliseconds < MEAN_MILLISECONDS


def test_the_title_only_records_come_from_at_least_ten_listings_not_in_the_set_in_full():
    records = load(PUBLIC)
    cuts = [r for r in records if "-title-only" in r["id"]]
    in_full = {r["url"] for r in records if "-title-only" not in r["id"]}
    assert len({r["url"] for r in cuts}) >= 10
    assert not {r["url"] for r in cuts} & in_full


def test_each_measured_contract_value_reaches_the_target(scored, capsys):
    counts = scored[2]
    measured = []
    for value in get_args(ContractType):
        c = counts[f"contract_type.{value}"]
        if c.labelled >= CONTRACT_VALUE_MINIMUM:
            assert c.precision >= TARGETS["contract_type"][0], f"{value} precision {c.precision:.0%}"
            measured.append(value)
    with capsys.disabled():
        print(f"\ncontract values measured: {', '.join(measured)}")
    assert {"permanent", "fixed_term", "employee"} <= set(measured)
    assert set(MEASURED_CONTRACT_TYPES) <= set(measured), "a contract filter would act on an unmeasured value"


def test_the_seniority_filter_acts_only_on_measured_levels(scored):
    """A level is measured with 5 labels (T10, 13 Dec) and the precision target on that level alone."""
    counts = scored[2]
    target = TARGETS["seniority_stated"][0]
    for level in MEASURED_SENIORITY:
        c = counts[f"seniority_stated.{level}"]
        assert c.labelled >= CONTRACT_VALUE_MINIMUM, f"the seniority filter would act on unmeasured {level}"
        assert c.precision >= target, f"{level} precision {c.precision:.0%}"


def test_contract_values_score_one_by_one():
    labels = {name: {"value": "unknown", "quote": None} for name in SCALARS}
    contracts = [{"value": "permanent", "quote": "x"}, {"value": "freelance_vat", "quote": "x"}]
    record = {"id": "x", "text": "Engineer\nContratto a tempo indeterminato.", "company": None}
    entries = {"skills": [], "spoken_languages": [], "contract_type": contracts}
    counts, _ = evaluate([record | {"labels": labels | entries}])
    assert (counts["contract_type"].right, counts["contract_type"].missed) == (1, 1)
    assert counts["contract_type.freelance_vat"].recall == 0
