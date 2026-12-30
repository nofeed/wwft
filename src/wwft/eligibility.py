"""Can the user be hired for a remote job? Only from the region the listing states; never guessed."""

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Literal, TypedDict

from wwft.claims import normalize

Region = Literal["open", "restricted", "unrecognised"]
# A time zone an ad states ("CET +/- 3 hours", "GMT+1", "European time zones") is not a hiring region.
_ONE_ZONE = (
    r"\b(CET|CEST|EET|EEST|WET|WEST|BST|GMT|UTC|PST|PDT|EST|EDT|CST|CDT|MST|MDT)\b"
    r"(?:\s*(\+/-|[+±-])\s*(\d{1,2}(?:[:.]\d+)?)(?:\s*(?:h|hrs?|hours?)\b)?)?"
)
_ONE = re.compile(_ONE_ZONE)
_ZONE_WORDS = re.compile(r"\b(?:time\s*zones?|fusi\s+orari)\b")
# Standard UTC offsets in hours, daylight saving time ignored.
_OFFSETS = {
    "WET": 0, "GMT": 0, "UTC": 0, "CET": 1, "WEST": 1, "BST": 1, "CEST": 2, "EET": 2, "EEST": 3,
    "EST": -5, "EDT": -4, "CST": -6, "CDT": -5, "MST": -7, "MDT": -6, "PST": -8, "PDT": -7,
}  # fmt: skip
_US = (-8, -5)
_EUROPE = (0, 3)
_ZONE_PLACES: dict[str, tuple[float, float]] = {
    "usa": _US, "us": _US, "united states": _US, "north america": _US, "canada": _US,
    "americas": (-8, -3), "latam": (-8, -3), "europe": _EUROPE, "european": _EUROPE, "europei": _EUROPE,
    "emea": (-1, 4), "uk": (0, 0), "africa": (-1, 4), "middle east": (2, 4), "india": (5.5, 5.5),
    "apac": (5, 12), "asia": (5, 9),
}  # fmt: skip
_WORKDAY_HOURS = 9  # 9:00 to 18:00 on both sides
_PLACE = r"(?:\w+\s+){0,2}\w+"  # one to three words: "Europe", "North America", "United States"
_JOIN = r"(?:\s*[&,/]\s*|\s+and\s+)"
_ZONE = re.compile(
    rf"{_ONE_ZONE}(?:\s*(?:to|-|–)\s*{_ONE_ZONE})?(?:\s*(?i:time\s*zones?|timezones?)\b)?"
    rf"|(?i:\b(?:(?:{_PLACE}{_JOIN}){{1,8}}(?:\w+\s+){{0,2}}|(?:\w+\s+)?)time\s*zones?\b|\bfusi\s+orari(?:\s+europei)?\b)"
)
_EMPTY_PARENS = re.compile(r"\([\s/,;&+-]*\)")
_ANYWHERE_IN = re.compile(
    r"\banywhere\s+(?:in|within)\s+(?!the world\b)"
)  # "Anywhere in Spain" is Spain, not worldwide
_NEGATION = re.compile(r"\b(?:non|except|excluding|excl|outside)\b", re.IGNORECASE)
_NEGATES_PLACE = re.compile(r"\b(?:no|not|but|excluded|without)\W*$")  # only when a place follows
_GLUE = re.compile(
    r"\b(?:only|or|and|in|within|based|from|the|of|solo|e|o|residents|citizens|remote|full|fully|hybrid|flexible|job|first|100)\b|[\W_]+"
)


class _Region(TypedDict):
    names: list[str]
    covers: list[str]


class _Data(TypedDict):
    version: int
    source: str
    blocs: dict[str, list[str]]
    states: dict[str, list[str]]
    countries: dict[str, list[str]]
    regions: dict[str, _Region]


@cache
def _data() -> _Data:
    data: _Data = json.loads(files("wwft").joinpath("regions.json").read_text(encoding="utf-8"))
    return data


@cache
def _covers() -> dict[str, frozenset[str]]:
    """Country code or region id -> the countries it covers."""
    data = _data()
    countries = {code: frozenset({code}) for code in data["countries"]}
    return countries | {key: frozenset(region["covers"]) for key, region in data["regions"].items()}


def place_keys() -> set[str]:
    return set(_covers())


def region_id(key: str) -> str:
    """A region a `remote.region_coverage` entry replaces the countries of, e.g. eu or europe."""
    if key.strip().lower() not in _data()["regions"]:
        raise ValueError(f"unknown region {key!r}; known: {', '.join(_data()['regions'])}")
    return key.strip().lower()


def country_code(code: str) -> str:
    if code.strip().lower() not in _data()["countries"]:
        raise ValueError(f"unknown country code {code!r}: use a two-letter ISO code such as it")
    return code.strip().lower()


def blocs() -> dict[str, set[str]]:
    return {bloc: set(codes) for bloc, codes in _data()["blocs"].items()}


def _plain(text: str) -> str:
    return _ANYWHERE_IN.sub("", normalize(text))


@dataclass(frozen=True)
class Places:
    """Every name a stated hiring region can use, and the countries each one covers."""

    by_name: Mapping[str, frozenset[str]]
    pattern: re.Pattern[str]

    def named(self, text: str) -> list[frozenset[str]]:
        return [self.by_name[name] for name in self.pattern.findall(_plain(text))]

    def negated(self, text: str) -> bool:
        """A place directly after "no", "not", "but", "excluded" or "without": "Europe (no UK)"."""
        plain = _plain(text)
        return any(_NEGATES_PLACE.search(plain[: found.start()]) for found in self.pattern.finditer(plain))

    def has_unnamed(self, text: str) -> bool:
        """Words left once the places and the glue between them are taken out: "Milan" in "USA, Milan"."""
        return bool(_GLUE.sub("", self.pattern.sub(" ", _plain(text))))


def hiring_places(extra: Iterable[Mapping[str, list[str]]], coverage: Mapping[str, list[str]]) -> Places:
    """Core's names in English and the pack languages plus the names packs add; `coverage` replaces the
    countries core gives a region (the user's `remote.region_coverage`)."""
    data = _data()
    covers = _covers() | {key: frozenset(codes) for key, codes in coverage.items()}
    names = [
        data["countries"],
        data["states"],
        {key: region["names"] for key, region in data["regions"].items()},
        *extra,
    ]
    by_name: dict[str, frozenset[str]] = {}
    owner: dict[str, str] = {}
    for added in names:
        for key, found in added.items():
            for name in found:
                if owner.setdefault(normalize(name), key) != key:
                    raise ValueError(f"{name!r} names both {owner[normalize(name)]!r} and {key!r}")
                by_name[normalize(name)] = covers[key]
    words = "|".join(re.escape(name) for name in sorted(by_name, key=len, reverse=True))
    return Places(by_name, re.compile(rf"(?<![a-z0-9])(?:{words})(?![a-z0-9])"))


@cache
def _country_by_name() -> dict[str, str]:
    return {normalize(name): code for code, found in _data()["countries"].items() for name in found}


def country_named(name: str) -> str | None:
    """The uppercase ISO code of a country's name."""
    code = _country_by_name().get(normalize(name))
    return code and code.upper()


def country_stated(country: str | None) -> str | None:
    """The uppercase ISO code of the country a source's field states by code or name; None for other text."""
    code = (country or "").strip()
    return country_named(code) or (code.upper() if code.lower() in _data()["countries"] else None)


@cache
def _place_by_name() -> dict[str, str]:
    data = _data()
    wider = [*data["states"].items(), *((key, region["names"]) for key, region in data["regions"].items())]
    return _country_by_name() | {normalize(name): key for key, found in wider for name in found}


def place_named(name: str) -> str | None:
    """The uppercase ISO code of the country a name (a US state's too) stands for, or a region's id."""
    place = _place_by_name().get(normalize(name))
    return place.upper() if place in _data()["countries"] else place


def only_glue(text: str) -> bool:
    """Nothing but words that name no place ("Fully remote", "Remote job"), or nothing at all."""
    return not _GLUE.sub("", normalize(text))


def work_right(code: str) -> str:
    """A `work_rights` entry, stored lowercase: a bloc (eu, eea) or a country's ISO code (uk, Italy too)."""
    code = code.strip()
    if code.lower() in blocs():
        return code.lower()
    if country := country_stated(code):
        return country.lower()
    raise ValueError(f"unknown country or bloc {code!r}: use eu, eea or a two-letter code such as it")


def rights_for(markets: list[str]) -> list[str]:
    """What setup proposes from the countries your locations are in: EU, else EEA, else the country."""
    eu, eea = blocs()["eu"], blocs()["eea"]
    return list(dict.fromkeys("eu" if c in eu else "eea" if c in eea else c for c in markets))


def split_zone(stated: str | None) -> tuple[str | None, str | None]:
    """A stated hiring region split into (the places it names, the time zone it states)."""
    text = (stated or "").strip()
    zones = [match.group().strip() for match in _ZONE.finditer(text)]
    rest = _EMPTY_PARENS.sub(" ", _ZONE.sub(" ", text))
    region = " ".join(rest.split()).strip(" ,;/-+") if zones else text
    return (region if re.search(r"\w", region) else None), ("; ".join(zones) or None)


def region_verdict(hiring_region: str | None, work_rights: list[str], known: Places) -> Region:
    """Open when the stated region is empty or a place it names covers your rights; restricted when
    every word of it is a place and none covers them; unrecognised ("Non-EU", "USA, Milan", "Berlin")
    otherwise: shown with a flag, never set aside."""
    text = (hiring_region or "").strip()
    if not text:
        return "open"
    named = known.named(text)
    rights = {country for right in work_rights for country in blocs().get(right, {right})}
    if _NEGATION.search(text) or known.negated(text):
        return "unrecognised"
    if any(rights & covered for covered in named):
        return "open"
    if known.has_unnamed(text):
        return "unrecognised"
    return "restricted" if named else "open"  # nothing but glue ("Remote", "Hybrid") states no region


def _abbreviation_range(name: str, sign: str | None, number: str | None) -> tuple[float, float]:
    offset = _OFFSETS[name]
    if not number:
        return offset, offset
    hours, _, minutes = number.partition(":")
    shift = float(hours) + float(minutes or 0) / 60
    if name in ("GMT", "UTC") and sign in ("+", "-"):  # "GMT+1" is a zone, "CET +/- 3h" a tolerance
        zone = offset + shift if sign == "+" else offset - shift
        return zone, zone
    return offset - shift, offset + shift


def _zone_range(part: str) -> tuple[float, float] | None:
    named = [_abbreviation_range(*found.groups()) for found in _ONE.finditer(part)]
    if not named:
        places = re.split(_JOIN, _ZONE_WORDS.sub("", part.lower()).strip())
        if any(place.strip() not in _ZONE_PLACES for place in places):
            return None
        named = [_ZONE_PLACES[place.strip()] for place in places]
    return min(low for low, _ in named), max(high for _, high in named)


def zone_overlap(stated: str, local: float) -> float | None:
    """The most hours a workday at your UTC offset shares with one in a stated zone ("EST to PST";
    "Europe time zones"); None when any part of it is not recognised."""
    ranges = [_zone_range(part) for part in stated.split("; ")]
    known = [found for found in ranges if found]
    if len(known) < len(ranges):
        return None
    gap = min(max(low - x, x - high, 0) for low, high in known for x in (local - 24, local, local + 24))
    return max(_WORKDAY_HOURS - gap, 0)
