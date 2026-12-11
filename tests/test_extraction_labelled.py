import pytest
from support.labelled import PUBLIC, evaluate, job_of, load, report

from wwft.extraction import extract, listing_text

# field: (precision target, recall floor, fewest said, fewest labelled). Measured recall is 91-100% on salary
# and 91-94% on contract_type; the floors sit below it so a field that goes silent fails, not a tuning step.
TARGETS = {"salary": (0.95, 0.8, 30, 30), "contract_type": (0.95, 0.75, 8, 8)}
MEAN_MILLISECONDS = 250
REQUIRED_LANGUAGE_PRECISION = 0.9  # the pass bar; measured 92%
REQUIRED_LANGUAGE_MINIMUM = 30
# Reported only: skills.requirement has no pass bar.
REPORTED_ONLY = (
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
