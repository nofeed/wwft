"""Wording that limits where a remote hire may live ("must be based in the EU", "US only")."""

import re

from wwft.extraction.models import Stated
from wwft.extraction.vocabulary import negator_before

_BLOCS = r"US|USA|UK|EU|EMEA|LATAM|Europe|Canada"
_RESTRICTION = re.compile(
    r"(?:must|have to|need to) (?:be )?(?:based|located|resident|living) in [^.,;\n]{2,40}|"
    r"(?:only )?(?:open to|available to|for) (?:candidates|applicants) (?:based |located |"
    r"residing )?in [^.,;\n]{2,40}|"
    rf"\b(?:{_BLOCS})[- ]only\b|"
    r"(?:right|authori[sz]ation) to work in [^.,;\n]{2,30}",
    re.IGNORECASE,
)
# "Non EU citizens must be based in Italy": a negator naming a bloc qualifies people, not the restriction.
_BLOC_AFTER = re.compile(rf"\s*(?:{_BLOCS})\b", re.IGNORECASE)
CONFIDENCE = 0.7


def _cancelled(text: str, start: int) -> bool:
    negator = negator_before(text, start)
    return negator is not None and not _BLOC_AFTER.match(negator["rest"])


def region_restriction(text: str) -> Stated[str] | None:
    match = next((m for m in _RESTRICTION.finditer(text) if not _cancelled(text, m.start())), None)
    return Stated(value=match[0].strip(), quote=match[0], confidence=CONFIDENCE) if match else None
