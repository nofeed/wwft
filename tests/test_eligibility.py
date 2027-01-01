import time

import pytest
from support.rules import residence

from wwft.eligibility import hiring_places, rights_for, split_zone, work_right, zone_overlap

CORE = hiring_places([], {})


def _verdict(region, rights, known):
    return residence(rights, known).of_listing({"hiring_region": region}).verdict


@pytest.mark.parametrize(
    ("region", "verdict"),
    [
        ("Worldwide", "open"),
        ("Worldwide (US preferred)", "open"),
        ("Anywhere, US hours", "open"),
        ("España", "country"),
        ("Anywhere in the world", "open"),
        ("Europe, EMEA, Germany", "open"),
        ("EU only", "open"),
        ("Remote, Italy only", "open"),
        ("Remote - Spain only", "country"),
        ("USA, Europe", "open"),
        ("Unione Europea", "open"),  # core names places in the pack languages too
        ("", "silent"),
        (None, "silent"),
        ("USA Only", "elsewhere"),
        ("USA", "elsewhere"),
        (" UK ", "elsewhere"),
        ("Canada, US", "elsewhere"),
        ("LATAM", "elsewhere"),
        ("Colombia only", "elsewhere"),
        ("Ukraine", "elsewhere"),
        ("Africa", "elsewhere"),
        ("Turkey", "elsewhere"),
        ("China only", "elsewhere"),
        ("Middle East", "elsewhere"),
        ("Papua New Guinea", "elsewhere"),
        ("Berlin", "unclear"),  # names no country or region wwft knows: flagged, not guessed
        ("Remote - Narnia", "unclear"),
    ],
)
def test_regions_for_an_eu_citizen(region, verdict):
    assert _verdict(region, ["eu"], CORE) == verdict


@pytest.mark.parametrize(
    ("region", "verdict"),
    [
        ("USA, Milan", "unclear"),  # a known place beside an unknown one: neither passed nor set aside
        ("Non-EU", "unclear"),
        ("Worldwide except EU", "unclear"),
        ("except EU", "unclear"),
        ("Anywhere", "open"),
        ("Anywhere in Spain", "country"),
        ("Anywhere in USA", "elsewhere"),
        ("New Mexico only", "elsewhere"),  # a US state, not Mexico
        ("Mexico", "elsewhere"),
        ("Anywhere in the US", "elsewhere"),
        ("US residents only", "elsewhere"),
        ("Solo Stati Uniti", "elsewhere"),
        ("Stati Uniti e Canada", "elsewhere"),
        ("Georgia", "unclear"),  # country or US state: never guessed
        ("Georgia, USA", "elsewhere"),
        ("GA", "elsewhere"),
        ("Tbilisi", "elsewhere"),
        ("Full remote", "silent"),
        ("Remote job", "silent"),
        ("100% remote", "silent"),
        ("Fully remote", "silent"),
        ("Remote only", "silent"),
        ("Remote-first", "silent"),
        ("Remote", "silent"),  # filler states no region
        ("Hybrid", "silent"),
    ],
)
def test_wording_around_places_for_an_eu_citizen(region, verdict):
    assert _verdict(region, ["eu"], CORE) == verdict


def test_rights_are_blocs_or_countries():
    assert _verdict("UK", ["it", "gb"], CORE) == "country"
    assert _verdict("Germany", ["it"], CORE) == "elsewhere"
    assert _verdict("Norway", ["eea"], CORE) == "country"
    assert _verdict("España", ["gb"], CORE) == "elsewhere"


@pytest.mark.parametrize(("rights", "verdict"), [(["eea"], "open"), (["ch"], "open"), (["gb"], "elsewhere")])
def test_eea_and_swiss_rights_satisfy_eu_and_eea_ads(rights, verdict):
    assert _verdict("EU only", rights, CORE) == verdict
    assert _verdict("EEA", rights, CORE) == verdict
    assert _verdict("Europe", rights, CORE) == "open"


def test_your_coverage_replaces_wwfts_for_a_region():
    assert _verdict("EU only", ["gb"], hiring_places([], {"eu": ["gb", "it"]})) == "open"
    assert _verdict("EU only", ["ch"], hiring_places([], {"eu": ["it"]})) == "elsewhere"


@pytest.mark.parametrize(
    ("stated", "split"),
    [
        ("CET +/- 3 hours", (None, "CET +/- 3 hours")),
        ("Europe, CET", ("Europe", "CET")),
        ("GMT+1", (None, "GMT+1")),
        ("Americas (EST)", ("Americas", "EST")),
        ("UTC-3 to UTC+3", (None, "UTC-3 to UTC+3")),
        ("European time zones", (None, "European time zones")),
        ("USA timezones", (None, "USA timezones")),
        ("Americas & Europe time zones", (None, "Americas & Europe time zones")),
        ("Americas, Europe time zones", (None, "Americas, Europe time zones")),
        ("Americas and Europe time zones", (None, "Americas and Europe time zones")),
        ("North America, CET", ("North America", "CET")),
        ("North America, Europe time zones", (None, "North America, Europe time zones")),
        ("United States & Canada time zones", (None, "United States & Canada time zones")),
        ("United States, Canada time zones", (None, "United States, Canada time zones")),
        ("New Zealand, Australia time zones", (None, "New Zealand, Australia time zones")),
        ("US/Canada time zones", (None, "US/Canada time zones")),
        ("Europe/Africa time zone", (None, "Europe/Africa time zone")),
        ("Brand Europe time zones", ("Brand", "Europe time zones")),
        ("Brand and Europe time zones", (None, "Brand and Europe time zones")),
        ("Poland time zones", (None, "Poland time zones")),
        ("UTC+5.5", (None, "UTC+5.5")),
        ("North America (EST/PST)", ("North America", "EST; PST")),
        ("Estonia", ("Estonia", None)),  # an abbreviation inside a word is not a zone
        ("USA Only", ("USA Only", None)),
        (None, (None, None)),
    ],
)
def test_a_time_zone_is_kept_apart_from_the_region(stated, split):
    assert split_zone(stated) == split


@pytest.mark.parametrize(
    ("region", "rights"),
    [("Not US", "us"), ("No US", "us"), ("Europe (no UK)", "gb"), ("Europe but UK", "gb"),
     ("Europe excluded UK", "gb"), ("Europe without UK", "gb"), ("Europe, but not UK", "gb")],
)  # fmt: skip
def test_no_and_not_are_negations(region, rights):
    assert _verdict(region, [rights], CORE) == "unclear"


def test_a_time_zone_list_never_restricts():
    region, _ = split_zone("Europe, Africa time zones")
    assert _verdict(region, ["us"], CORE) == "silent"


def test_a_long_list_without_a_time_zone_is_split_in_linear_time():
    start = time.perf_counter()
    split_zone("a, " * 20000)
    assert time.perf_counter() - start < 0.5


@pytest.mark.parametrize(
    ("stated", "verdict"),
    [
        ("Remote - but must reside in Italy", "open"),
        ("Italy (EU), no sponsorship", "open"),
        ("Italia, but flexible", "open"),
        ("Nordic, Italy", "open"),
        ("Italy, but US time zone", "silent"),  # the whole text is read as the zone
        ("Germany, Europe time zones", "silent"),
    ],
)
def test_no_or_but_before_a_word_that_is_not_a_place_is_not_a_negation(stated, verdict):
    assert _verdict(split_zone(stated)[0], ["it"], CORE) == verdict


def test_nordic_italy_and_nottingham_are_not_negations():
    assert _verdict("Nordic, Italy", ["it"], CORE) == "open"
    assert _verdict("Nottingham", ["it"], CORE) == "unclear"


def test_a_pack_name_that_two_places_share_is_refused():
    with pytest.raises(ValueError, match="names both"):
        hiring_places([{"it": ["Italien"], "de": ["Italien"]}], {})


def test_a_pack_adds_names_for_known_places():
    assert _verdict("Italien", ["it"], CORE) == "unclear"
    assert _verdict("Italien", ["it"], hiring_places([{"it": ["Italien"]}], {})) == "open"


def test_setup_proposes_eu_eea_or_the_country():
    assert rights_for(["it", "no", "ch", "it"]) == ["eu", "eea", "ch"]


def test_work_rights_are_blocs_or_iso_countries():
    assert [work_right(code) for code in (" eu", "IT", "eea", "uk", "Italia", "tr", "Côte d'Ivoire")] == [
        "eu", "it", "eea", "gb", "it", "tr", "ci",
    ]  # fmt: skip
    for wrong in ("mars", "ITA", "iy", ""):
        with pytest.raises(ValueError, match="unknown country or bloc"):
            work_right(wrong)


def test_a_us_state_names_a_hiring_region_but_is_not_a_work_right():
    with pytest.raises(ValueError, match="unknown country or bloc"):
        work_right("California")


@pytest.mark.parametrize(
    ("zone", "local", "hours"),
    [
        ("USA, Canada, USA timezones", 1, 3),  # EST is 6 h from CET
        ("CET", 1, 9),
        ("CET +/- 3h", -5, 6),  # the tolerance widens the zone to UTC-2
        ("EST to PST", 1, 3),
        ("UTC-3 to UTC+3", -5, 7),
        ("GMT+1", -5, 3),
        ("EST; PST", -8, 9),
        ("fusi orari europei", 1, 9),
        ("Europe/Africa time zone", -5, 5),
        ("UTC+5:30", 1, 4.5),
        ("India time zones", 1, 4.5),
        ("APAC time zones", -8, 5),  # NZ evening meets the US West morning across the date line
        ("Poland time zones", 1, None),
        ("Brand and Europe time zones", 1, None),
    ],
)
def test_overlap_is_the_most_workday_hours_a_stated_zone_shares_with_yours(zone, local, hours):
    assert zone_overlap(zone, local) == hours
