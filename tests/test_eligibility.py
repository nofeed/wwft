import time

import pytest

from wwft.eligibility import hiring_places, region_verdict, rights_for, split_zone, work_right, zone_overlap

CORE = hiring_places([], {})


@pytest.mark.parametrize(
    ("region", "verdict"),
    [
        ("Worldwide", "open"),
        ("Worldwide (US preferred)", "open"),
        ("Anywhere, US hours", "open"),
        ("España", "open"),
        ("Anywhere in the world", "open"),
        ("Europe, EMEA, Germany", "open"),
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
        ("Remote - Narnia", "unrecognised"),
    ],
)
def test_regions_for_an_eu_citizen(region, verdict):
    assert region_verdict(region, ["eu"], CORE) == verdict


@pytest.mark.parametrize(
    ("region", "verdict"),
    [
        ("USA, Milan", "unrecognised"),  # a known place beside an unknown one: neither passed nor set aside
        ("Non-EU", "unrecognised"),
        ("Worldwide except EU", "unrecognised"),
        ("except EU", "unrecognised"),
        ("Anywhere", "open"),
        ("Anywhere in Spain", "open"),
        ("Anywhere in USA", "restricted"),
        ("New Mexico only", "restricted"),  # a US state, not Mexico
        ("Mexico", "restricted"),
        ("Anywhere in the US", "restricted"),
        ("US residents only", "restricted"),
        ("Solo Stati Uniti", "restricted"),
        ("Stati Uniti e Canada", "restricted"),
        ("Georgia", "unrecognised"),  # country or US state: never guessed
        ("Georgia, USA", "restricted"),
        ("Atlanta, GA", "unrecognised"),  # a two-letter code in a text may be any word
        ("Smart working", "open"),
        ("Poste à distance", "open"),
        ("Work from home", "open"),
        ("Remoto/a", "open"),
        ("Tbilisi", "restricted"),
        ("Full remote", "open"),
        ("Remote job", "open"),
        ("100% remote", "open"),
        ("Fully remote", "open"),
        ("Remote only", "open"),
        ("Remote-first", "open"),
        ("Remote", "open"),  # filler states no region
        ("Hybrid", "open"),
    ],
)
def test_wording_around_places_for_an_eu_citizen(region, verdict):
    assert region_verdict(region, ["eu"], CORE) == verdict


def test_rights_are_blocs_or_countries():
    assert region_verdict("UK", ["it", "gb"], CORE) == "open"
    assert region_verdict("Germany", ["it"], CORE) == "restricted"
    assert region_verdict("Norway", ["eea"], CORE) == "open"
    assert region_verdict("España", ["gb"], CORE) == "restricted"


@pytest.mark.parametrize(("rights", "verdict"), [(["eea"], "open"), (["ch"], "open"), (["gb"], "restricted")])
def test_eea_and_swiss_rights_satisfy_eu_and_eea_ads(rights, verdict):
    assert region_verdict("EU only", rights, CORE) == verdict
    assert region_verdict("EEA", rights, CORE) == verdict
    assert region_verdict("Europe", rights, CORE) == "open"


def test_your_coverage_replaces_wwfts_for_a_region():
    assert region_verdict("EU only", ["gb"], hiring_places([], {"eu": ["gb", "it"]})) == "open"
    assert region_verdict("EU only", ["ch"], hiring_places([], {"eu": ["it"]})) == "restricted"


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
    assert region_verdict(region, [rights], CORE) == "unrecognised"


def test_a_time_zone_list_never_restricts():
    region, _ = split_zone("Europe, Africa time zones")
    assert region_verdict(region, ["us"], CORE) == "open"


def test_a_long_list_without_a_time_zone_is_split_in_linear_time():
    start = time.perf_counter()
    split_zone("a, " * 20000)
    assert time.perf_counter() - start < 0.5


@pytest.mark.parametrize(
    "stated",
    ["Remote - but must reside in Italy", "Italy (EU), no sponsorship", "Italia, but flexible",
     "Italy, but US time zone", "Nordic, Italy", "Germany, Europe time zones"],
)  # fmt: skip
def test_no_or_but_before_a_word_that_is_not_a_place_is_not_a_negation(stated):
    assert region_verdict(split_zone(stated)[0], ["it"], CORE) == "open"


def test_nordic_italy_and_nottingham_are_not_negations():
    assert region_verdict("Nordic, Italy", ["it"], CORE) == "open"
    assert region_verdict("Nottingham", ["it"], CORE) == "unrecognised"


def test_a_pack_name_that_two_places_share_is_refused():
    with pytest.raises(ValueError, match="names both"):
        hiring_places([{"it": ["Italien"], "de": ["Italien"]}], {})


def test_a_pack_adds_names_for_known_places():
    assert region_verdict("Italien", ["it"], CORE) == "unrecognised"
    assert region_verdict("Italien", ["it"], hiring_places([{"it": ["Italien"]}], {})) == "open"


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
