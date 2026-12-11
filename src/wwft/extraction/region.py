"""Wording that limits where a remote hire may live ("must be based in the EU", "US only")."""

import re

from wwft.extraction.models import Stated

_RESTRICTION = re.compile(
    r"(?:must|have to|need to) (?:be )?(?:based|located|resident|living) in [^.,;\n]{2,40}|"
    r"(?:only )?(?:open to|available to|for) (?:candidates|applicants) (?:based |located |"
    r"residing )?in [^.,;\n]{2,40}|"
    r"\b(?:US|USA|UK|EU|EMEA|LATAM|Europe|Canada)[- ]only\b|"
    r"(?:right|authori[sz]ation) to work in [^.,;\n]{2,30}",
    re.IGNORECASE,
)
_NEGATION = re.compile(r"(?:\bnot|n['’]t|\bno\b|\bnever|\bnicht|\bkein\w*)[^.;\n]{0,20}$", re.IGNORECASE)
NEGATION_REACH = 40
CONFIDENCE = 0.7


def region_restriction(text: str) -> Stated[str] | None:
    match = next(
        (
            m
            for m in _RESTRICTION.finditer(text)
            if not _NEGATION.search(text[max(0, m.start() - NEGATION_REACH) : m.start()])
        ),
        None,
    )
    return Stated(value=match[0].strip(), quote=match[0], confidence=CONFIDENCE) if match else None
