"""Where a remote job makes you live, only from the places its sources and its ad state; never guessed."""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from wwft.claims import normalize
from wwft.eligibility import Places, blocs, country_name, country_stated, names_state, split_zone
from wwft.packs.localities import Gazetteer
from wwft.sources import office_option

# "country": a whole country you may work in, which may still let you live elsewhere.
Verdict = Literal["silent", "open", "country", "unclear", "elsewhere"]
_BEST_FIRST: tuple[Verdict, ...] = ("open", "country", "unclear", "elsewhere")
_CHOICE = re.compile(r"\s*[/;|]\s*|\s+(?:or|o)\s+")  # lowercase: "Portland, OR" is one place
_PART = re.compile(r"[,()\[\]:]|\s[-–—]\s")
# Words beside a place that name none.
_NO_PLACE = re.compile(
    r"\b(?:home ?office|home|office|wfh|work(?:ing)?|from|telework|teletravail|time|part|contract|permanent|"
    r"temporary|position|role|hours?|location|country|countries|nationwide|any|all|across|throughout|within)\b"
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

    def of_job(self, listings: Iterable[Mapping[str, Any]], required: Iterable[str]) -> Found:
        """What the ad requires wins over its listings; any listing open to you opens the job."""
        source = _best([self.of_listing(fields) for fields in listings])
        wordings = [(text, split_zone(text)[0] or "") for text in required]
        said = [
            Found(self.of_text(where, required=True).verdict, text)
            for text, where in wordings
            if self._readable(where)
        ]
        quote = "; ".join(dict.fromkeys(found.quote for found in said))
        if len({found.verdict for found in said}) > 1:
            return Found("unclear", quote)
        if said:
            return Found(said[0].verdict, quote)
        unread = next((text for text, where in wordings if self._rest(where)), None)
        return Found("unclear", unread) if unread and source.verdict in ("silent", "open") else source

    def of_listing(self, fields: Mapping[str, Any]) -> Found:
        """Each place a listing offers is judged alone; its source's country stands for those naming none."""
        region, location = fields.get("hiring_region") or "", fields.get("location") or ""
        texts = [*([] if region in location else [region]), *location.split(" · ")]
        stated = [split_zone(text)[0] or "" for text in texts if not office_option(text)]
        options = [option for text in stated for option in _CHOICE.split(text)]
        options = [option for option in options if self._says_something(option)] or [""]
        country = (country_stated(fields.get("country")) or "").lower()
        keys = {key for option in options for key in self.places.keys(option)}
        if country and keys and country not in keys and all(self._is_country(key) for key in keys):
            return Found("unclear", f"{'; '.join(stated)} (source: {country_name(country)})")
        return _best([self.of_text(option, country) for option in options])

    def of_text(self, text: str, country: str = "", *, required: bool = False) -> Found:
        """One stated place; `country` is its source's, for a text that names none."""
        keys = set(self.places.keys(text))
        quote = text.strip() if text.count("(") == text.count(")") else text.strip(" ()")
        if country and not keys:
            keys, quote = {country}, f"{quote} ({country_name(country)})" if quote else country_name(country)
        rights = {code for right in self.work_rights for code in blocs().get(right, {right})}
        countries = {key for key in keys if self._is_country(key)}
        rest = self._rest(text, country)
        # A town of yours before a country is in that country ("Naples, Florida").
        own_town = any(map(self.towns.names_place, rest if not countries else self._after_country(text)))
        if self.places.negated(text):
            return Found("unclear", quote)
        if any(rights & self.places.covers[key] for key in keys - countries) or countries & self.markets:
            several = required and len(countries) > 1 and not _CHOICE.search(text)
            return Found("unclear" if several else "open", quote)
        if own_town:
            return Found("unclear" if countries else "open", quote)
        if not countries:
            return Found("unclear" if rest else "elsewhere" if keys else "silent", quote)
        if len(countries) > 1 and (rest or required) and not _CHOICE.search(text):
            return Found("unclear", quote)
        if required or rest or names_state(text) or not countries & rights:
            return Found("elsewhere", quote)
        return Found("country", quote, frozenset(countries & rights))

    def _is_country(self, key: str) -> bool:
        return self.places.covers[key] == {key}

    def _readable(self, text: str) -> bool:
        return bool(self.places.keys(text)) or any(map(self.towns.names_place, self._rest(text)))

    def _says_something(self, text: str) -> bool:
        return bool(self.places.keys(text) or self._rest(text))

    def _after_country(self, text: str) -> list[str]:
        parts = [part.strip() for part in _PART.split(text)]
        last = max((i for i, part in enumerate(parts) if self.places.keys(part)), default=-1)
        return parts[last + 1 :]

    def _rest(self, text: str, country: str = "") -> list[str]:
        """The parts naming a place that is no country or region: "Madrid" in "Madrid, Spain"."""
        parts = [part.strip() for part in _PART.split(text) if not self.towns.names_no_place(part)]
        return [
            part
            for part in parts
            if self.places.unnamed(_NO_PLACE.sub(" ", normalize(part))) not in ([], [country])
        ]


def _best(found: list[Found]) -> Found:
    """The most open verdict, with every quote behind it."""
    for verdict in _BEST_FIRST:
        if same := [one for one in found if one.verdict == verdict]:
            quote = "; ".join(dict.fromkeys(one.quote for one in same))
            return Found(verdict, quote, frozenset().union(*(one.countries for one in same)))
    return Found("silent")
