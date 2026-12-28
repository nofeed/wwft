"""Wording that limits where a remote hire may live ("must be based in the EU", "US only")."""

import re

from wwft.extraction.models import Stated
from wwft.extraction.vocabulary import negator_before

_BLOCS = r"US|USA|UK|EU|EMEA|LATAM|Europe|Canada"
_LIVING = r"(?:(?:based|located|resident|residing|reside|living|live) (?:with)?in)"
_PLACES = r"[^.,;\n]{2,40}(?-i:,\s+(?:(?:or|and)\s+)?[A-Z][^.,;\n]{1,30})*"  # "Berlin, Munich, or Porto"
# A stated requirement wins over the ad's "Location:" line.
_RESTRICTIONS = (
    re.compile(
        rf"(?:must|have to|need to|required to) (?:currently )?(?:be )?{_LIVING} {_PLACES}|"
        rf"(?:open to|available (?:to|for)|only for|considering|accepting|hiring) (?:[\w-]+ ){{0,2}}"
        rf"(?:candidates|applicants) (?:{_LIVING}|in) {_PLACES}|"
        rf"\b(?:{_BLOCS})[- ]only\b|"
        r"(?:right|authori[sz]ation) to work in [^.,;\n]{2,30}",
        re.IGNORECASE,
    ),
    re.compile(
        r"^[^\w\n]*Location:(?!\s*(?:fully |100% )?remote\W*$)\s*[^\n]{2,60}", re.IGNORECASE | re.MULTILINE
    ),
)
# "Non EU citizens must be based in Italy": a negator naming a bloc qualifies people, not the restriction.
_BLOC_AFTER = re.compile(rf"\s*(?:{_BLOCS})", re.IGNORECASE)
CONFIDENCE = 0.7


def _cancelled(text: str, start: int) -> bool:
    negator = negator_before(text, start)
    return negator is not None and not _BLOC_AFTER.match(negator["rest"])


def region_restriction(text: str) -> Stated[str] | None:
    found = (m for pattern in _RESTRICTIONS for m in pattern.finditer(text))
    match = next((m for m in found if not _cancelled(text, m.start())), None)
    return Stated(value=match[0].strip(), quote=match[0], confidence=CONFIDENCE) if match else None
