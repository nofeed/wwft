import pytest

from wwft.packs import load_packs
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


def test_every_province_stands_at_its_capital(italy_places):
    (pack,) = load_packs(["it"])
    for code, province in pack.provinces.items():
        found = italy_places.locate(f"{province.capital} ({code})")
        assert found and found.kind == "municipality" and found.provinces == [code]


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
        ("Brianza", ("Brianza", "area", ["MB"])),
        ("Hinterland milanese", ("hinterland milanese", "area", ["MI"])),
        ("Bergamo e provincia", ("Bergamo", "province", ["BG"])),
        ("Monza e della Brianza", ("Monza e della Brianza", "province", ["MB"])),
        ("Castro (LE)", ("Castro", "municipality", ["LE"])),
    ],
)
def test_names_areas_and_provinces(italy_places, location, expected):
    found = italy_places.locate(location)
    assert found and (found.name, found.kind, found.provinces) == expected


def test_an_area_stands_at_its_first_provinces_capital(italy_places):
    brianza, monza = italy_places.locate("Brianza"), italy_places.locate("Monza")
    assert brianza and monza and (brianza.lat, brianza.lon) == (monza.lat, monza.lon)


@pytest.mark.parametrize(
    "location", ["Castro", "Castro (MI)", "Lombardia", "Remote", "zona Navigli", "Atlantide e provincia", ""]
)
def test_no_guess(italy_places, location):
    """A name two provinces share, a region, or no place at all resolves to nothing."""
    assert italy_places.locate(location) is None
