"""What an agency's post says about itself: its authorisation line, what it does for the client (leases
staff, or only recruits), and a client that hires directly."""

import re
from functools import cache

from wwft.extraction.models import AgencySignal, Stated
from wwft.extraction.vocabulary import any_of, vocabulary

CONFIDENCE = 0.9


def _literal(words: list[str]) -> str:
    """Words matched literally, either apostrophe."""
    return any_of(words).replace("'", "['’]")


@cache
def _patterns() -> dict[AgencySignal, re.Pattern[str]]:
    words = vocabulary().agency
    patterns: dict[AgencySignal, re.Pattern[str]] = {
        "authorisation_line": re.compile(rf"(?<!\w)(?:{_literal(words.authorisation)})", re.IGNORECASE)
    }
    found: dict[AgencySignal, list[str]] = {
        "direct_hire": words.direct_hire,
        "somministrazione": words.somministrazione,
        "ricerca_selezione": words.ricerca_selezione,
        "staff_leasing": words.staff_leasing,
    }
    for signal, listed in found.items():
        patterns[signal] = re.compile(rf"(?<!\w)(?:{_literal(listed)})(?!\w)", re.IGNORECASE)
    return patterns


def agency_signals(text: str) -> list[Stated[AgencySignal]]:
    found: list[Stated[AgencySignal]] = []
    for signal, pattern in _patterns().items():
        if match := pattern.search(text):
            found.append(Stated(value=signal, quote=match[0], confidence=CONFIDENCE))
    return found
