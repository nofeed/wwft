from statistics import fmean

import pytest

from wwft.packs import Area, load_packs
from wwft.packs.localities import Gazetteer


@pytest.fixture(scope="module")
def italy_places():
    return Gazetteer(load_packs(["it"]))


def test_the_pack_ships_every_comune_with_province_and_coordinates():
    (pack,) = load_packs(["it"])
    assert len(pack.municipalities) > 7800
    assert {m.province for m in pack.municipalities} == set(pack.provinces)
    assert all(35.4 < m.lat < 47.2 and 6.6 < m.lon < 18.6 for m in pack.municipalities)
    assert {code for area in pack.areas for code in area.provinces} <= set(pack.provinces)
    assert pack.municipalities_source and "CC BY 4.0" in pack.municipalities_source


def _mean_of_capitals(places, code, capitals):
    found = [places.locate(f"{capital} ({code})") for capital in capitals]
    assert all(place and place.kind == "municipality" and place.provinces == [code] for place in found)
    return pytest.approx((fmean(p.lat for p in found), fmean(p.lon for p in found)))


def test_every_province_stands_at_the_mean_of_its_capitals(italy_places):
    (pack,) = load_packs(["it"])
    for code, province in pack.provinces.items():
        found = italy_places.locate(f"provincia di {province.capitals[0]} ({code})")
        assert found and (found.kind, found.provinces) == ("province", [code])
        assert (found.lat, found.lon) == _mean_of_capitals(italy_places, code, province.capitals)


@pytest.mark.parametrize(
    ("code", "capitals"),
    [
        ("BT", ["Andria", "Barletta", "Trani"]), ("CI", ["Carbonia", "Iglesias"]),
        ("FC", ["Cesena", "Forlì"]), ("MS", ["Carrara", "Massa"]), ("OG", ["Lanusei", "Tortolì"]),
        ("OT", ["Olbia", "Tempio Pausania"]), ("PU", ["Pesaro", "Urbino"]), ("VS", ["Sanluri", "Villacidro"]),
    ],
)  # fmt: skip
def test_a_province_with_several_capitals_stands_at_their_mean(italy_places, code, capitals):
    (pack,) = load_packs(["it"])
    assert pack.provinces[code].capitals == capitals
    found = italy_places.locate(pack.provinces[code].name)
    assert found and (found.lat, found.lon) == _mean_of_capitals(italy_places, code, capitals)


@pytest.mark.parametrize(
    "location",
    ["Sesto San Giovanni", "Sesto San Giovanni (MI), Lombardia, Italia", "zona Sesto San Giovanni"],
)
def test_a_job_in_sesto_san_giovanni_is_in_the_milan_area(italy_places, location):
    found = italy_places.locate(location)
    assert found and (found.name, found.kind, found.provinces) == (
        "Sesto San Giovanni",
        "municipality",
        ["MI"],
    )
    assert (found.lat, found.lon) == pytest.approx((45.535, 9.242), abs=0.01)
    milano = italy_places.locate("Milano")
    assert milano and milano.provinces == found.provinces


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("Milan, Italy", ("Milano", "municipality", ["MI"])),  # the pack's English names
        ("Bozen", ("Bolzano", "municipality", ["BZ"])),  # the other official language
        ("Brianza", ("Brianza", "area", ["MB", "LC", "CO"])),
        ("Brianza (LC)", ("Brianza", "area", ["MB", "LC", "CO"])),
        ("Monza Brianza", ("Monza e Brianza", "area", ["MB"])),
        ("Hinterland milanese", ("hinterland milanese", "area", ["MI"])),
        ("Bergamo e provincia", ("Bergamo", "province", ["BG"])),
        ("provincia di Bergamo", ("Bergamo", "province", ["BG"])),
        ("Monza e della Brianza", ("Monza e della Brianza", "province", ["MB"])),
        ("Castro (LE)", ("Castro", "municipality", ["LE"])),
        ("castro (le)", ("Castro", "municipality", ["LE"])),
        ("Castro, Lecce", ("Castro", "municipality", ["LE"])),  # the other part tells homonyms apart
        ("Livo, Trento, Italia", ("Livo", "municipality", ["TN"])),
        ("Hybrid - Milano", ("Milano", "municipality", ["MI"])),  # the pack's work-mode words name no place
        ("Milano, MI", ("Milano", "municipality", ["MI"])),  # a later province code reads as "(MI)"
        ("Castro, LE", ("Castro", "municipality", ["LE"])),
        ("Milano, Lazio", ("Milano", "municipality", ["MI"])),  # a region is not checked against the city
        ("Remote, Milano", ("Milano", "municipality", ["MI"])),
        ("Milano (Ibrido)", ("Milano", "municipality", ["MI"])),
        ("Da remoto / Sesto San Giovanni", ("Sesto San Giovanni", "municipality", ["MI"])),
        ("Smart working - Milano", ("Milano", "municipality", ["MI"])),
    ],
)
def test_names_areas_and_provinces(italy_places, location, expected):
    found = italy_places.locate(location)
    assert found and (found.name, found.kind, found.provinces) == expected


def test_an_area_stands_at_its_first_provinces_capital(italy_places):
    brianza, monza = italy_places.locate("Brianza"), italy_places.locate("Monza")
    assert brianza and monza and (brianza.lat, brianza.lon) == (monza.lat, monza.lon)


@pytest.mark.parametrize(
    "location",
    [
        "Castro", "Castro e provincia", "Castro (MI)", "Bergamo (MI)", "Brianza (BG)", "Lombardia", "Remote",
        "zona Navigli", "Atlantide e provincia", "", "Venice, CA", "Naples, FL", "Florence, Alabama, USA",
        "Hybrid - Remote", "Milano, RM", "Milano (MI), RM",
    ],
)  # fmt: skip
def test_no_guess(italy_places, location):
    """A homonym, a code that doesn't match, a region, a foreign place or an unknown part: nothing."""
    assert italy_places.locate(location) is None


def test_a_homonym_never_falls_back_to_an_area_of_the_same_name():
    (pack,) = load_packs(["it"])
    castro = Area(name="Castro", provinces=["MI"])
    places = Gazetteer([pack.model_copy(update={"areas": [*pack.areas, castro]})])
    assert places.locate("Castro") is None


def test_the_packs_region_words_are_known_parts():
    (pack,) = load_packs(["it"])
    places = Gazetteer([pack.model_copy(update={"region_names": {"europe": ["Europa"]}})])
    found = places.locate("Milano, Europa")
    assert found and found.name == "Milano"


def test_a_job_in_several_places_is_at_the_first(italy_places):
    assert italy_places.locate("Milano · Roma") == italy_places.locate("Milano")
