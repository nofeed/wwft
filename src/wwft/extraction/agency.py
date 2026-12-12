"""What an agency's post says about itself: its authorisation line, and a client that hires directly."""

import re
from functools import cache, reduce

from wwft.extraction.models import AgencySignal, Stated
from wwft.extraction.vocabulary import any_of
from wwft.packs import AgencyWords, installed_packs, union_words

CONFIDENCE = 0.9


@cache
def _patterns() -> dict[AgencySignal, re.Pattern[str]]:
    words = reduce(union_words, (pack.agency_words for pack in installed_packs()), AgencyWords())
    authorisation, direct = (
        any_of(found).replace("'", "['’]") for found in (words.authorisation, words.direct_hire)
    )
    return {
        "authorisation_line": re.compile(rf"(?<!\w)(?:{authorisation})", re.IGNORECASE),
        "direct_hire": re.compile(rf"(?<!\w)(?:{direct})(?!\w)", re.IGNORECASE),
    }


def agency_signals(text: str) -> list[Stated[AgencySignal]]:
    found: list[Stated[AgencySignal]] = []
    for signal, pattern in _patterns().items():
        if match := pattern.search(text):
            found.append(Stated(value=signal, quote=match[0], confidence=CONFIDENCE))
    return found
