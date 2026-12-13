import pytest
from support.labelled import PUBLIC, SCALARS, evaluate, job_of, load, report

from wwft.extraction import extract, listing_text

# field: (precision target, recall floor, fewest said, fewest labelled). The floor sits below the measured
# recall so a field that goes silent fails, not a tuning step.
TARGETS = {
    "salary": (0.95, 0.9, 70, 70),
    "pay_basis": (0.95, 0.85, 60, 70),
    "seniority_stated": (0.95, 0.9, 40, 40),
}
MEAN_MILLISECONDS = 250
REQUIRED_LANGUAGE_PRECISION = 0.9  # the pass bar; measured 92%
REQUIRED_LANGUAGE_MINIMUM = 30
# Reported only: contract_type until T3 makes it multi-valued; skills.requirement has no pass bar; payments a
# year and target pay have too few examples to measure.
REPORTED_ONLY = (
    "contract_type",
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


def test_an_empty_contract_list_scores_as_unknown():
    labels = {name: {"value": "unknown", "quote": None} for name in SCALARS}
    record = {"id": "x", "text": "Engineer\nWe build things.", "company": None}
    counts, _ = evaluate([record | {"labels": labels | {"skills": [], "spoken_languages": []}}])
    assert (counts["contract_type"].both_unknown, counts["contract_type"].said) == (1, 0)
