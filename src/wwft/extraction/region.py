"""Where the ad's wording says a remote hire may live ("must be based in the EU", "US only")."""

import re

from wwft.extraction.models import Stated
from wwft.extraction.vocabulary import negator_before

_BLOCS = r"US|USA|UK|EU|EMEA|LATAM|Europe|Canada"
_LIVING = r"(?:(?:based|located|resident|residing|reside|living|live) (?:with)?in)"
_PEOPLE = r"(?:[\w-]+ ){0,2}(?:candidates|applicants)"
_ABBREVIATED = r"U\.S\.(?:A\.)?|U\.K\."
_NAME = rf"(?-i:(?:the\s+)?(?=[A-Z]))(?:{_ABBREVIATED}|[^.,;\n])"
_PLACES = rf"{_NAME}{{1,40}}(?:,\s+(?:(?:or|and)\s+)?{_NAME}{{1,30}})*"  # "Berlin, Munich, or the UK"
_REQUIRED = re.compile(
    rf"(?:must|have to|need to|required to) (?:currently )?(?:be )?"
    rf"(?:{_LIVING}|(?:a )?resident of) {_PLACES}|"
    rf"(?:only (?:for|to|considering|accepting)|open only to) {_PEOPLE} (?:{_LIVING}|in) {_PLACES}",
    re.IGNORECASE,
)
_LOCATION = re.compile(
    r"^[^\w\n]*Location:(?!\s*(?:fully |100% )?remote\W*$)(?![^\n]*\b(?:HQ|headquarter\w*|offices?)\b)"
    rf"\s*(?:{_ABBREVIATED}|[^.\n]){{2,60}}",
    re.IGNORECASE | re.MULTILINE,
)
# May be about a benefit, pay or a visa: "parental leave (UK only)".
_HINT = re.compile(
    rf"(?:open to|available (?:to|for)|considering|accepting|hiring) {_PEOPLE} "
    rf"(?:{_LIVING}|in|within|across) {_PLACES}|"
    rf"(?:anywhere (?:with)?in|remote(?:ly)? within) (?![^.\n]{{0,60}}\b(?:day|week|month)s?\b){_PLACES}|"
    rf"\bremote \((?:{_BLOCS})\)|\b(?:{_BLOCS})[- ]only\b|"
    rf"(?:right|authori[sz]ation|authori[sz]ed) to work in {_PLACES}",
    re.IGNORECASE,
)
# "Non EU citizens must be based in Italy": a negator naming a bloc qualifies people, not the restriction.
_BLOC_AFTER = re.compile(rf"\s*(?:{_BLOCS})", re.IGNORECASE)
CLEAR = 0.9
_UNSURE = 0.7


def _cancelled(text: str, start: int) -> bool:
    negator = negator_before(text, start)
    return negator is not None and not _BLOC_AFTER.match(negator["rest"])


def _stated(pattern: re.Pattern[str], text: str, confidence: float) -> list[Stated[str]]:
    found = (m[0] for m in pattern.finditer(text) if not _cancelled(text, m.start()))
    return [Stated(value=quote.strip(), quote=quote, confidence=confidence) for quote in found]


def region_restrictions(text: str) -> list[Stated[str]]:
    """What the ad requires; else its "Location:" lines and every wording that may say so."""
    lines = _stated(_LOCATION, text, CLEAR)
    return _stated(_REQUIRED, text, CLEAR) or lines + _stated(_HINT, text, _UNSURE)
