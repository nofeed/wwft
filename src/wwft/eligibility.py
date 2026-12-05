"""Can the user be hired for a remote job? Only from the region the listing states; never guessed."""

import re

from wwft.claims import normalize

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


BLOCS = {"EU": EU, "EEA": EEA}
COUNTRIES = set(COUNTRY_NAMES) | EEA


def work_right(code: str) -> str:
    """A `work_rights` entry: a bloc as EU or EEA, a country as its lowercase ISO code."""
    code = code.strip()
    if code.upper() in BLOCS:
        return code.upper()
    if code.lower() in COUNTRIES:
        return code.lower()
    raise ValueError(f"unknown country or bloc {code!r}: use EU, EEA or a two-letter code such as it")


def rights_for(markets: list[str]) -> list[str]:
    """What setup proposes from the countries your locations are in: EU for an EU country."""
    return list(dict.fromkeys("EU" if code in EU else code for code in markets))


def _named(text: str, word: str) -> bool:
    return re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text) is not None


def restriction(hiring_region: str | None, work_rights: list[str]) -> str | None:
    """The stated region, when it names places and none of them covers your work rights; else None."""
    text = normalize(hiring_region or "")
    if not text or any(_named(text, word) for word in WORLDWIDE):
        return None
    rights = {country for right in work_rights for country in BLOCS.get(right, {right})}
    named = [covered for region, covered in REGIONS.items() if _named(text, region)]
    named += [{code} for code, names in COUNTRY_NAMES.items() if any(_named(text, n) for n in names)]
    if not named or any(rights & covered for covered in named):
        return None
    return (hiring_region or "").strip()
