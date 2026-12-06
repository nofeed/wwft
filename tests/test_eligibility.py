import pytest

from wwft.eligibility import hiring_places, region_verdict, rights_for, work_right

CORE = hiring_places([])


@pytest.mark.parametrize(
    ("region", "verdict"),
    [
        ("Worldwide", "open"),
        ("Worldwide (US preferred)", "open"),
        ("Anywhere, US hours", "open"),
        ("España", "open"),
        ("Anywhere in the world", "open"),
        ("Europe, EMEA, Germany, European timezones", "open"),
        ("EU only", "open"),
        ("Remote, Italy only", "open"),
        ("Remote - Spain only", "open"),
        ("USA, Europe", "open"),
        ("Unione Europea", "open"),  # core names places in the pack languages too
        ("", "open"),
        (None, "open"),
        ("USA Only", "restricted"),
        ("USA", "restricted"),
        (" UK ", "restricted"),
        ("Canada, US", "restricted"),
        ("LATAM", "restricted"),
        ("Colombia only", "restricted"),
        ("Ukraine", "restricted"),
        ("Africa", "restricted"),
        ("Turkey", "restricted"),
        ("China only", "restricted"),
        ("Middle East", "restricted"),
        ("Papua New Guinea", "restricted"),
        ("Berlin", "unrecognised"),  # names no country or region wwft knows: flagged, not guessed
        ("UTC-3 to UTC+3", "unrecognised"),
    ],
)
def test_regions_for_an_eu_citizen(region, verdict):
    assert region_verdict(region, ["EU"], CORE) == verdict


def test_rights_are_blocs_or_countries():
    assert region_verdict("UK", ["it", "gb"], CORE) == "open"
    assert region_verdict("Germany", ["it"], CORE) == "restricted"
    assert region_verdict("Norway", ["EEA"], CORE) == "open"
    assert region_verdict("CET +/- 3 hours", ["ch"], CORE) == "open"  # a European time zone, not EU only
    assert region_verdict("España", ["gb"], CORE) == "restricted"


@pytest.mark.parametrize(("rights", "verdict"), [(["EEA"], "open"), (["ch"], "open"), (["gb"], "restricted")])
def test_eea_and_swiss_rights_satisfy_an_eu_ad(rights, verdict):
    assert region_verdict("EU only", rights, CORE) == verdict
    assert region_verdict("Europe", rights, CORE) == "open"


def test_a_pack_adds_names_for_known_places():
    assert region_verdict("Italien", ["it"], CORE) == "unrecognised"
    assert region_verdict("Italien", ["it"], hiring_places([{"it": ["Italien"]}])) == "open"


def test_setup_proposes_eu_eea_or_the_country():
    assert rights_for(["it", "no", "ch", "it"]) == ["EU", "EEA", "ch"]


def test_work_rights_are_blocs_or_iso_countries():
    assert [work_right(code) for code in (" eu", "IT", "eea", "uk", "Italia", "tr", "Côte d'Ivoire")] == [
        "EU", "it", "EEA", "gb", "it", "tr", "ci",
    ]  # fmt: skip
    for wrong in ("mars", "ITA", "iy", ""):
        with pytest.raises(ValueError, match="unknown country or bloc"):
            work_right(wrong)
