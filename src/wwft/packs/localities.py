"""Where a location is: a municipality with its province and coordinates, a province, or an area."""

import re
from statistics import fmean
from typing import Literal

from pydantic import BaseModel

from wwft.claims import normalize
from wwft.packs import Area, MarketPack, Municipality, place_parts

_PROVINCE_CODE = re.compile(r"\(\s*([A-Za-z]{2})\s*\)")  # "Castro (BG)"


class Locality(BaseModel):
    name: str  # as the pack spells it
    kind: Literal["municipality", "province", "area"]
    provinces: list[str]  # province codes; a municipality's own
    # A province stands at the mean of its capitals; an area at its first province.
    lat: float
    lon: float


def _templates(phrases: list[str]) -> list[re.Pattern[str]]:
    return [re.compile(re.escape(normalize(phrase)).replace(r"\{place\}", "(.+)")) for phrase in phrases]


def _municipality(municipality: Municipality) -> Locality:
    return Locality(
        name=municipality.name,
        kind="municipality",
        provinces=[municipality.province],
        lat=municipality.lat,
        lon=municipality.lon,
    )


class _PackPlaces:
    def __init__(self, pack: MarketPack) -> None:
        self.pack = pack
        self.municipalities: dict[str, list[Municipality]] = {}
        for municipality in pack.municipalities:
            for name in municipality.names():
                self.municipalities.setdefault(normalize(name), []).append(municipality)
        self.areas = {normalize(name): area for area in pack.areas for name in area.names()}
        self.provinces = {normalize(province.name): code for code, province in pack.provinces.items()}
        # The pack's own spelling of its places (Milan -> Milano); its regions are places too.
        self.spelling = {
            normalize(name): normalize(place.name) for place in pack.places for name in place.names()
        }
        phrases = pack.work_mode_phrases
        # Work-mode words a location carries ("Hybrid - Milano") name no place.
        self.work_modes = {
            normalize(w)
            for w in [*phrases.remote, *phrases.partial_remote, *phrases.hybrid, *pack.remote_search_words]
        }
        self.countries = {normalize(name) for name in pack.country_names}
        # Parts that are the pack's own words but no municipality: its places, province codes, region words.
        self.known = self.spelling.keys() | {
            normalize(name) for names in pack.region_names.values() for name in names
        }
        self.codes = {code.lower(): code for code in pack.provinces}
        self.around = _templates(pack.area_phrases.around)
        self.widened = _templates(pack.area_phrases.province)

    def locate(self, location: str, code: str | None) -> Locality | None:
        """The first part naming a place; the others must be places too, and may only tell homonyms apart."""
        parts = [part for part in place_parts(location, [self.pack]) or [] if part not in self.work_modes]
        # A province code after the first part ("Milano, MI") reads as "(MI)": it must match.
        stated = {self.codes[part] for part in parts[1:] if part in self.codes}
        if len(stated | ({code} if code else set())) > 1:
            return None
        code = code or next(iter(stated), None)
        parts = parts[:1] + [part for part in parts[1:] if part not in self.codes]
        named = [self._candidates(part) for part in parts]
        if not all(found or part in self.known for part, found in zip(parts, named, strict=True)):
            return None  # "Venice, CA" is not Venezia
        at = next((i for i, found in enumerate(named) if found), None)
        if at is None:
            return None
        found = [place for place in named[at] if code in (None, *place.provinces)]
        if len(found) > 1:
            around = {
                c for i, other in enumerate(named) if i != at for place in other for c in place.provinces
            }
            found = [place for place in found if around & set(place.provinces)]
        return found[0] if len(found) == 1 else None

    def _candidates(self, part: str) -> list[Locality]:
        """Every place a part may name, in any area wording ("zona X", "X e provincia")."""
        for pattern in self.around:
            if matched := pattern.fullmatch(part):
                return self._named(matched[1])
        for pattern in self.widened:
            if matched := pattern.fullmatch(part):
                codes = dict.fromkeys(place.provinces[0] for place in self._named(matched[1]))
                return [self._province(code) for code in codes]
        return self._named(part)

    def _named(self, name: str) -> list[Locality]:
        """Municipalities first, then an area, then a province."""
        wanted = self.spelling.get(name, name)
        if wanted in self.municipalities:
            return [_municipality(m) for m in self.municipalities[wanted]]
        if wanted in self.areas:
            return [self._area(self.areas[wanted])]
        return [self._province(self.provinces[wanted])] if wanted in self.provinces else []

    def _point(self, code: str) -> tuple[float, float]:
        capitals = [
            next(m for m in self.municipalities[normalize(name)] if m.province == code)
            for name in self.pack.provinces[code].capitals
        ]
        return fmean(m.lat for m in capitals), fmean(m.lon for m in capitals)

    def _province(self, code: str) -> Locality:
        lat, lon = self._point(code)
        name = self.pack.provinces[code].name
        return Locality(name=name, kind="province", provinces=[code], lat=lat, lon=lon)

    def _area(self, area: Area) -> Locality:
        lat, lon = self._point(area.provinces[0])
        return Locality(name=area.name, kind="area", provinces=area.provinces, lat=lat, lon=lon)


class Gazetteer:
    """Every pack's municipalities, provinces and areas, indexed once for many lookups."""

    def __init__(self, packs: list[MarketPack]) -> None:
        self._packs = [_PackPlaces(pack) for pack in packs]

    def locate(self, location: str) -> Locality | None:
        """The place a location names ("Sesto San Giovanni (MI), Italia"); None unless exactly one.

        A "(XX)" province code must match; a homonym needs a code or another part naming its province.
        """
        hint = _PROVINCE_CODE.search(location)
        code = hint[1].upper() if hint else None
        return next((found for places in self._packs if (found := places.locate(location, code))), None)

    def names_place(self, part: str) -> bool:
        """A part that is one of the packs' places or its homonyms, whatever stands beside it."""
        wanted = normalize(part)
        return any(wanted in places.spelling or places._candidates(wanted) for places in self._packs)

    def names_no_place(self, part: str) -> bool:
        """A work-mode or country word ("Remote", "Italia"), which a location may hold instead of a place."""
        wanted = normalize(part)
        return any(wanted in places.work_modes | places.countries for places in self._packs)
