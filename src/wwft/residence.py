"""Where a remote job makes you live, only from the places its sources and its ad state; never guessed."""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple

from wwft.claims import normalize
from wwft.eligibility import Places, blocs, country_name, country_stated, names_state, split_zone
from wwft.extraction.models import Stated
from wwft.packs.localities import Gazetteer
from wwft.sources import office_option, says_remote

# "country": a whole country you may work in, which may still let you live elsewhere.
Verdict = Literal["silent", "open", "country", "unclear", "elsewhere"]
_BEST_FIRST: tuple[Verdict, ...] = ("open", "country", "unclear", "elsewhere")
# Lowercase "or": "Portland, OR" is one place, as is "Berlin (m/w/d)".
_CHOICE = re.compile(r"\s*(?:(?<!\b\w)/(?!\w\b)|[;|])\s*|\s+(?:or|o)\s+")
_PART = re.compile(r"[,()\[\]:]|\s[-–—]\s")
# Words beside a country that name no place in it.
_NO_PLACE = re.compile(
    r"\b(?:home ?office|home ?based|home|office|headquarters|hq|wfh|work(?:ing)?|from|telework|telecommute|"
    r"teletravail|teletrabajo|remoto|en|distributed|virtual|friendly|eligible|field|multiple|various|locations?|"
    r"time|part|contract|freelance|b2b|permanent|temporary|position|role|hours?|republic|kingdom|federal|"
    r"mainland|rest|city|tbd|not|specified|n/a|m/w/d|m/f/d|w/m/d|f/m/d|country|countries|nationwide|bundesweit|"
    r"deutschlandweit|poste|a|distance|werken|op|afstand|any|all|across|throughout|within)\b|#\S+"
)


@dataclass(frozen=True)
class Found:
    verdict: Verdict
    quote: str = ""
    countries: frozenset[str] = frozenset()  # lowercase codes, for "country"


@dataclass(frozen=True)
class Residence:
    markets: frozenset[str]  # lowercase country codes
    work_rights: list[str]
    places: Places
    towns: Gazetteer

    def of_job(self, listings: Iterable[Mapping[str, Any]], required: Iterable[Stated[str]]) -> Found:
        """What the ad requires wins over its listings; any listing open to you opens the job."""
        source = _best([self.of_listing(fields) for fields in listings])
        said, unread = [], ""
        places = [stated for stated in required if split_zone(stated.value)[0]]
        for stated in places:
            options = _CHOICE.split(stated.value)
            if any(self._read(option).keys or self._read(option).towns for option in options):
                said.append(_best([self._required(option) for option in options]).verdict)
            else:
                unread = unread or stated.quote
        if said:
            return Found(
                said[0] if len(set(said)) == 1 else "unclear",
                "; ".join(dict.fromkeys(stated.quote for stated in places)),
            )
        return Found("unclear", unread) if unread and source.verdict in ("silent", "open") else source

    def of_listing(self, fields: Mapping[str, Any]) -> Found:
        """Each place a listing offers is judged alone; its source's country stands for those naming none."""
        region, location = fields.get("hiring_region") or "", fields.get("location") or ""
        texts = [*([] if region in location else [region]), *location.split(" · ")]
        stated = [text for text in texts if split_zone(text)[0]]
        options = [option for text in stated for option in _offered(split_zone(text)[0] or "")]
        options = [option for option in options if any(self._read(option))] or [""]
        country = (country_stated(fields.get("country")) or "").lower()
        keys = {key for option in options for key in self._read(option).keys}
        best = _best([self.of_text(option, country) for option in options])
        office = any(map(office_option, stated))  # the source's country may be the office's
        if country and keys and country not in keys and all(map(self._is_country, keys)) and not office:
            best = Found("unclear")
        elif not country or country in keys:
            return Found(best.verdict, "; ".join(stated), best.countries)
        quote = f"{'; '.join(stated)} (source: {country_name(country)})" if stated else country_name(country)
        return Found(best.verdict, quote, best.countries)

    def of_text(self, text: str, country: str = "") -> Found:
        """One stated place; `country` is its source's, for a text that names none."""
        read = self._read(text, country)
        keys = read.keys or ({country} if country else set())
        rights = {code for right in self.work_rights for code in blocs().get(right, {right})}
        countries = {key for key in keys if self._is_country(key)}
        if self.places.negated(text):
            return Found("unclear")
        if any(rights & self.places.covers[key] for key in keys - countries) or countries & self.markets:
            return Found("open")
        if read.towns:  # "Milan, MI" is one place, "Rome, Georgia" may be abroad
            sure = not countries and (not read.unknown or self.towns.locate(text))
            return Found("open" if sure else "unclear")
        if not countries:
            return Found("unclear" if read.unknown else "elsewhere" if keys else "silent")
        if len(keys) > 1 and read.unknown:
            return Found("unclear")
        if read.unknown or names_state(text) or not countries & rights:
            return Found("elsewhere")
        return Found("country", countries=frozenset(countries & rights))

    def _required(self, option: str) -> Found:
        """A whole country the ad makes you live in is no note, and several at once are no clear choice."""
        found = self.of_text(option)
        if len(self._read(option).keys) > 1:
            return Found("unclear")
        return Found("elsewhere") if found.verdict == "country" else found

    def _is_country(self, key: str) -> bool:
        return self.places.covers[key] == {key}

    def _read(self, text: str, country: str = "") -> "_Read":
        parts = [part.strip() for part in _PART.split(text)]
        # A town's own name states no country ("Perosa Argentina").
        named = [not self.towns.names_place(part) and bool(self.places.keys(part)) for part in parts]
        # A town before a country is in that country ("Naples, Florida").
        last = max((i for i, found in enumerate(named) if found), default=-1)
        known = ", ".join(part for part, found in zip(parts, named, strict=True) if found)
        towns = [part for part in parts[last + 1 :] if self.towns.names_place(part)]
        unknown = [
            part
            for part in parts
            if part not in towns
            and not self.towns.names_no_place(part)
            and self.places.unnamed(_NO_PLACE.sub(" ", normalize(part))) not in ([], [country])
        ]
        return _Read(set(self.places.keys(known)), towns, unknown)


class _Read(NamedTuple):
    keys: set[str]  # the countries and regions named
    towns: list[str]  # of your markets, with no country after them
    unknown: list[str]  # any other place: "Madrid" in "Madrid, Spain"


def _offered(text: str) -> list[str]:
    """The places a location offers a remote hire: "Remote (Italy)" in "London or Remote (Italy)"."""
    options = _CHOICE.split(text)
    return [option for option in options if says_remote(option)] if office_option(text) else options


def _best(found: list[Found]) -> Found:
    """The most open verdict, with every quote behind it."""
    for verdict in _BEST_FIRST:
        if same := [one for one in found if one.verdict == verdict]:
            quote = "; ".join(dict.fromkeys(one.quote for one in same))
            return Found(verdict, quote, frozenset().union(*(one.countries for one in same)))
    return Found("silent")
