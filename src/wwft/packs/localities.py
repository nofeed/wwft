"""Where a location is: a municipality with its province and coordinates, a province, or an area."""

import re
from typing import Literal

from pydantic import BaseModel

from wwft.claims import normalize
from wwft.packs import Area, MarketPack, Municipality, location_parts, pack_place_name

_PROVINCE_CODE = re.compile(r"\(\s*([A-Za-z]{2})\s*\)")  # "Castro (BG)"


class Locality(BaseModel):
    name: str  # as the pack spells it
    kind: Literal["municipality", "province", "area"]
    provinces: list[str]  # province codes; a municipality's own
    # A province or area stands at its first province's capital.
    lat: float
    lon: float


def _templates(phrases: list[str]) -> list[re.Pattern[str]]:
    return [re.compile(re.escape(normalize(phrase)).replace(r"\{place\}", "(.+)")) for phrase in phrases]


class _PackPlaces:
    def __init__(self, pack: MarketPack) -> None:
        self.pack = pack
        self.municipalities: dict[str, list[Municipality]] = {}
        for municipality in pack.municipalities:
            for name in municipality.names():
                self.municipalities.setdefault(normalize(name), []).append(municipality)
        self.areas = {normalize(name): area for area in pack.areas for name in area.names()}
        self.provinces = {normalize(province.name): code for code, province in pack.provinces.items()}
        self.around = _templates(pack.area_phrases.around)
        self.widened = _templates(pack.area_phrases.province)

    def find(self, part: str, code: str | None) -> Locality | None:
        """A part of a location, with any area phrase ("zona X", "X e provincia") it is worded in."""
        for pattern in self.around:
            if matched := pattern.fullmatch(part):
                return self._named(matched[1], code)
        for pattern in self.widened:
            if (matched := pattern.fullmatch(part)) and (found := self._named(matched[1], code)):
                return self._province(found.provinces[0])
        return self._named(part, code)

    def _named(self, name: str, code: str | None) -> Locality | None:
        """A municipality first, then an area, then a province; a name several provinces share is none."""
        wanted = normalize(pack_place_name(name, [self.pack])[0])  # the pack's own spelling: Milan -> Milano
        found = [m for m in self.municipalities.get(wanted, []) if code in (None, m.province)]
        if len(found) == 1:
            (municipality,) = found
            return Locality(
                name=municipality.name,
                kind="municipality",
                provinces=[municipality.province],
                lat=municipality.lat,
                lon=municipality.lon,
            )
        if found:
            return None
        if wanted in self.areas:
            return self._area(self.areas[wanted])
        return self._province(self.provinces[wanted]) if wanted in self.provinces else None

    def _capital(self, code: str) -> Municipality:
        name = normalize(self.pack.provinces[code].capital)
        return next(m for m in self.municipalities[name] if m.province == code)

    def _province(self, code: str) -> Locality:
        capital = self._capital(code)
        name = self.pack.provinces[code].name
        return Locality(name=name, kind="province", provinces=[code], lat=capital.lat, lon=capital.lon)

    def _area(self, area: Area) -> Locality:
        capital = self._capital(area.provinces[0])
        return Locality(
            name=area.name, kind="area", provinces=area.provinces, lat=capital.lat, lon=capital.lon
        )


class Gazetteer:
    """Every pack's municipalities, provinces and areas, indexed once for many lookups."""

    def __init__(self, packs: list[MarketPack]) -> None:
        self._packs = [_PackPlaces(pack) for pack in packs]

    def locate(self, location: str) -> Locality | None:
        """The first part of a location that names one place ("Sesto San Giovanni (MI), Italia")."""
        hint = _PROVINCE_CODE.search(location)
        code = hint[1].upper() if hint else None
        for part in location_parts(location):
            for places in self._packs:
                if found := places.find(part, code):
                    return found
        return None
