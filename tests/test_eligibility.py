import pytest

from wwft.eligibility import eligibility


@pytest.mark.parametrize(
    ("region", "label"),
    [
        ("Worldwide", "eligible"),
        ("Anywhere in the world", "eligible"),
        ("Europe, EMEA, Germany, European timezones", "eligible"),
        ("EU only", "eligible"),
        ("Remote, Italy only", "eligible"),
        ("Americas, Europe", "eligible"),
        ("USA Only", "not_eligible"),
        ("UK", "not_eligible"),
        ("Canada, US", "not_eligible"),
        ("LATAM", "not_eligible"),
        ("Berlin", "unclear"),
        ("", "unclear"),
        (None, "unclear"),
    ],
)
def test_labels_for_an_italian_user(region, label):
    assert eligibility(region, {"it"}) == label


def test_uk_is_eligible_for_a_uk_market():
    assert eligibility("UK", {"gb"}) == "eligible"
