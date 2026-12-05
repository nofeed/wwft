import pytest

from wwft.eligibility import restriction, rights_for, work_right


@pytest.mark.parametrize(
    ("region", "restricted"),
    [
        ("Worldwide", None),
        ("Worldwide (US preferred)", None),
        ("Anywhere, US hours", None),
        ("España", None),
        ("Anywhere in the world", None),
        ("Europe, EMEA, Germany, European timezones", None),
        ("EU only", None),
        ("Remote, Italy only", None),
        ("USA, Europe", None),
        ("Berlin", None),  # names no country or region it knows: no guess
        ("", None),
        (None, None),
        ("USA Only", "USA Only"),
        ("USA", "USA"),
        (" UK ", "UK"),
        ("Canada, US", "Canada, US"),
        ("LATAM", "LATAM"),
        ("Remote - Spain only", None),
    ],
)
def test_restrictions_for_an_eu_citizen(region, restricted):
    assert restriction(region, ["EU"]) == restricted


def test_rights_are_blocs_or_countries():
    assert restriction("UK", ["it", "gb"]) is None
    assert restriction("Germany", ["it"]) == "Germany"
    assert restriction("Norway", ["EEA"]) is None
    assert restriction("CET +/- 3 hours", ["ch"]) is None  # a European time zone, not EU only
    assert restriction("España", ["gb"]) == "España"
    assert restriction("USA", []) == "USA"  # the caller skips the check when work_rights is unset


def test_setup_proposes_eu_for_an_eu_country():
    assert rights_for(["it", "ch", "it"]) == ["EU", "ch"]
    assert [work_right(code) for code in (" eu", "IT", "eea", "uk", "Italia", "tr")] == [
        "EU", "it", "EEA", "gb", "it", "tr",
    ]  # fmt: skip
    for wrong in ("mars", "ITA", ""):
        with pytest.raises(ValueError, match="unknown country or bloc"):
            work_right(wrong)
