"""Can the user be hired for a remote job? Only from the region the listing states; never guessed."""

import re
from typing import Literal

from wwft.claims import normalize

Eligibility = Literal["eligible", "not_eligible", "unclear"]

EU = {
    "at",
    "be",
    "bg",
    "hr",
    "cy",
    "cz",
    "dk",
    "ee",
    "fi",
    "fr",
    "de",
    "gr",
    "hu",
    "ie",
    "it",
    "lv",
    "lt",
    "lu",
    "mt",
    "nl",
    "pl",
    "pt",
    "ro",
    "sk",
    "si",
    "es",
    "se",
}
EEA = EU | {"no", "is", "li"}
COUNTRY_NAMES = {
    "it": ["italy", "italia"],
    "de": ["germany", "deutschland"],
    "fr": ["france"],
    "es": ["spain", "españa"],
    "pt": ["portugal"],
    "nl": ["netherlands", "the netherlands"],
    "be": ["belgium"],
    "at": ["austria"],
    "ch": ["switzerland"],
    "ie": ["ireland"],
    "pl": ["poland"],
    "se": ["sweden"],
    "dk": ["denmark"],
    "fi": ["finland"],
    "no": ["norway"],
    "cz": ["czechia", "czech republic"],
    "ro": ["romania"],
    "gr": ["greece"],
    "hu": ["hungary"],
    "gb": ["uk", "united kingdom", "great britain", "england"],
    "us": ["us", "usa", "united states", "u.s."],
    "ca": ["canada"],
    "mx": ["mexico"],
    "br": ["brazil"],
    "ar": ["argentina"],
    "in": ["india"],
    "au": ["australia"],
    "nz": ["new zealand"],
    "jp": ["japan"],
    "sg": ["singapore"],
    "il": ["israel"],
    "za": ["south africa"],
    "ph": ["philippines"],
}
WORLDWIDE = ["worldwide", "anywhere", "global", "globally", "international"]
REGIONS: dict[str, set[str]] = {
    "europe": EEA | {"ch", "gb"},
    "european": EEA | {"ch", "gb"},
    "eu": EU,
    "eea": EEA,
    "emea": EEA | {"ch", "gb"},
    "cet": EU,
    "cest": EU,
    "european timezones": EEA | {"ch", "gb"},
    "americas": {"us", "ca", "mx", "br", "ar"},
    "north america": {"us", "ca", "mx"},
    "latam": {"mx", "br", "ar"},
    "latin america": {"mx", "br", "ar"},
    "apac": {"in", "au", "nz", "jp", "sg", "ph"},
    "asia": {"in", "jp", "sg"},
}


def _named(text: str, word: str) -> bool:
    return re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text) is not None


def eligibility(hiring_region: str | None, countries: set[str]) -> Eligibility:
    """`countries` are the user's market countries (lowercase ISO codes)."""
    text = normalize(hiring_region or "")
    if not text:
        return "unclear"
    if any(_named(text, word) for word in WORLDWIDE):
        return "eligible"
    named_regions = [covered for region, covered in REGIONS.items() if _named(text, region)]
    named_countries = [code for code, names in COUNTRY_NAMES.items() if any(_named(text, n) for n in names)]
    if any(countries & covered for covered in named_regions) or countries & set(named_countries):
        return "eligible"
    if named_regions or named_countries:
        return "not_eligible"
    return "unclear"
