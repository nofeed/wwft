"""What an agency's post says about itself: its authorisation line, what it does for the client (leases
staff, or only recruits), and a client that hires directly."""

import re
from functools import cache

from wwft.extraction.models import AgencySignal, Stated
from wwft.extraction.vocabulary import any_spelling, first_mentions, vocabulary, whole_words

CONFIDENCE = 0.9


@cache
def _patterns() -> dict[AgencySignal, re.Pattern[str]]:
    words = vocabulary().agency
    patterns: dict[AgencySignal, re.Pattern[str]] = {
        "authorisation_line": re.compile(rf"(?<!\w)(?:{any_spelling(words.authorisation)})", re.IGNORECASE)
    }
    found: dict[AgencySignal, list[str]] = {
        "direct_hire": words.direct_hire,
        "somministrazione": words.somministrazione,
        "ricerca_selezione": words.ricerca_selezione,
        "staff_leasing": words.staff_leasing,
    }
    for signal, listed in found.items():
        patterns[signal] = whole_words(listed)
    return patterns


def agency_signals(text: str) -> list[Stated[AgencySignal]]:
    return first_mentions(text, _patterns(), CONFIDENCE)
