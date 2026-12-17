from typing import get_args

import pytest
from support.labelled import PASS_BAR, PUBLIC, SCALARS, evaluate, job_of, load, measured, report

from wwft.extraction import extract, listing_text
from wwft.extraction.models import ContractType
from wwft.hard_filters import MEASURED_CONTRACT_TYPES, MEASURED_SENIORITY
from wwft.packs import Seniority
from wwft.rank import MEASURED_WORK_MODES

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
# A seniority level is measured once the whole public set labels 5 of it (T10); below it, it only flags.
LEVEL_MINIMUMS = {f"seniority_stated.{level}": 5 for level in get_args(Seniority)}
MEAN_MILLISECONDS = 250
REQUIRED_LANGUAGE_PRECISION = 0.9  # the pass bar; measured 92%
REQUIRED_LANGUAGE_MINIMUM = 30
EVERGREEN_SAID = 8  # the public set's labels today: a quieter extractor fails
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


# Pass bar 11 counts the Italian part: the filters' measured switches read these counts.
@pytest.fixture(scope="module")
def italian(scored):
    return evaluate([r for r in scored[1] if r["language"] == "IT"])[0]


def test_report_and_targets(scored, italian, capsys):
    name, _, counts, milliseconds = scored
    with capsys.disabled():
        print("\n" + report(name, counts, milliseconds))
        print("\n" + report(f"{name}, Italian part (pass bar 11)", italian, milliseconds, pass_bar=True))
    assert "salary" in measured(italian, PASS_BAR)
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


def test_reserved_category_is_flag_only_until_open_also_is_measured(italian):
    """Pass bar 11 needs 5 reserved and 5 open-also ads; open-also is below it, so it flags (R2)."""
    done = measured(italian, PASS_BAR)
    assert italian["reserved_category"].labelled >= PASS_BAR["reserved_category"]
    assert not {"reserved_category", "reserved_category.open_also"} & done, "open-also is measured now"


def test_evergreen_is_measured_so_hide_evergreen_sets_aside(scored, italian):
    done = measured(italian, PASS_BAR)
    assert "evergreen" in done, "evergreen is not measured: hide_evergreen must only flag"
    assert scored[2]["evergreen"].said >= EVERGREEN_SAID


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


def test_the_pass_bar_holds_the_spec_minimums(italian):
    contracts = {f"contract_type.{value}": 5 for value in get_args(ContractType)}
    spec = {
        "salary": 20, **contracts, "working_time.part_time": 5, "reserved_category": 5,
        "reserved_category.open_also": 5, "evergreen": 5, "work_mode.hybrid": 10, "work_mode.remote": 10,
    }  # fmt: skip
    assert spec == PASS_BAR
    assert italian["contract_type.permanent"].labelled == 14


def test_the_contract_filter_acts_on_the_measured_values_only(italian, capsys):
    done = measured(italian, PASS_BAR)
    values = {value for value in get_args(ContractType) if f"contract_type.{value}" in done}
    with capsys.disabled():
        print(f"\ncontract values measured: {', '.join(sorted(values))}")
    assert values == MEASURED_CONTRACT_TYPES


def test_the_work_mode_filter_acts_on_the_measured_modes_only(italian):
    done = measured(italian, PASS_BAR)
    modes = {mode for mode in ("onsite", "hybrid", "remote") if f"work_mode.{mode}" in done}
    assert modes == MEASURED_WORK_MODES


def test_the_seniority_filter_acts_on_the_measured_levels_only(scored):
    """A level is measured with 5 labels in the whole set (T10, 13 Dec) and the precision target alone."""
    levels = {name.removeprefix("seniority_stated.") for name in measured(scored[2], LEVEL_MINIMUMS)}
    assert levels == MEASURED_SENIORITY


def test_contract_values_score_one_by_one():
    labels = {name: {"value": "unknown", "quote": None} for name in SCALARS}
    contracts = [{"value": "permanent", "quote": "x"}, {"value": "freelance_vat", "quote": "x"}]
    record = {"id": "x", "text": "Engineer\nContratto a tempo indeterminato.", "company": None}
    entries = {"skills": [], "spoken_languages": [], "contract_type": contracts}
    counts, _ = evaluate([record | {"labels": labels | entries}])
    assert (counts["contract_type"].right, counts["contract_type"].missed) == (1, 1)
    assert counts["contract_type.freelance_vat"].recall == 0
