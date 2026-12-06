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


class _Region(TypedDict):
    names: list[str]
    covers: list[str]


class _Data(TypedDict):
    source: str
    blocs: dict[str, list[str]]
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


def blocs() -> dict[str, set[str]]:
    return {bloc: set(codes) for bloc, codes in _data()["blocs"].items()}


@dataclass(frozen=True)
class Places:
    """Every name a stated hiring region can use, and the countries each one covers."""

    by_name: Mapping[str, frozenset[str]]
    pattern: re.Pattern[str]

    def named(self, text: str) -> list[frozenset[str]]:
        return [self.by_name[name] for name in self.pattern.findall(normalize(text))]


def hiring_places(extra: Iterable[Mapping[str, list[str]]]) -> Places:
    """Core's names in English and the pack languages, plus the names packs add."""
    data, covers = _data(), _covers()
    names = [data["countries"], {key: region["names"] for key, region in data["regions"].items()}, *extra]
    by_name = {
        normalize(name): covers[key] for added in names for key, found in added.items() for name in found
    }
    words = "|".join(re.escape(name) for name in sorted(by_name, key=len, reverse=True))
    return Places(by_name, re.compile(rf"(?<![a-z0-9])(?:{words})(?![a-z0-9])"))


@cache
def _country_by_name() -> dict[str, str]:
    return {normalize(name): code for code, found in _data()["countries"].items() for name in found}


def work_right(code: str) -> str:
    """A `work_rights` entry: a bloc as EU or EEA, a country as its lowercase ISO code (uk, Italy too)."""
    code = code.strip()
    if code.upper() in blocs():
        return code.upper()
    named = _country_by_name().get(normalize(code))
    if named or code.lower() in _data()["countries"]:
        return named or code.lower()
    raise ValueError(f"unknown country or bloc {code!r}: use EU, EEA or a two-letter code such as it")


def rights_for(markets: list[str]) -> list[str]:
    """What setup proposes from the countries your locations are in: EU, else EEA, else the country."""
    eu, eea = blocs()["EU"], blocs()["EEA"]
    return list(dict.fromkeys("EU" if c in eu else "EEA" if c in eea else c for c in markets))


def region_verdict(hiring_region: str | None, work_rights: list[str], known: Places) -> Region:
    """Open when the stated region is empty or a place it names covers your rights; restricted when it
    names places and none does; unrecognised when it names nothing wwft knows."""
    text = (hiring_region or "").strip()
    if not text:
        return "open"
    named = known.named(text)
    if not named:
        return "unrecognised"
    rights = {country for right in work_rights for country in blocs().get(right, {right})}
    return "open" if any(rights & covered for covered in named) else "restricted"
