"""Practical requirements (a driving licence, shifts, travel, a certificate): flags with their quote, never
skills, so skill fit does not count them twice (ruling 15, 11 Dec)."""

import re
from functools import cache
from typing import NamedTuple, get_args

from wwft.extraction.models import Practical, Stated
from wwft.extraction.vocabulary import any_spelling, negator_before, vocabulary

CONFIDENCE = 0.9


class _Patterns(NamedTuple):
    practical: dict[Practical, re.Pattern[str]]
    certificates: dict[str, re.Pattern[str]]


def _words(listed: list[str]) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w)(?:{any_spelling(listed)})(?!\w)", re.IGNORECASE)


@cache
def _patterns() -> _Patterns:
    words = vocabulary().practical
    return _Patterns(
        practical={value: _words(getattr(words, value)) for value in get_args(Practical)},
        certificates={name: _words(listed) for name, listed in words.certificates.items()},
    )


def _stated[K: str](text: str, patterns: dict[K, re.Pattern[str]]) -> list[Stated[K]]:
    """Each key with its first mention no negator ("non", "escluso") cancels."""
    found: list[Stated[K]] = []
    for key, pattern in patterns.items():
        quote = next((m[0] for m in pattern.finditer(text) if not negator_before(text, m.start())), None)
        if quote:
            found.append(Stated(value=key, quote=quote, confidence=CONFIDENCE))
    return found


def practical(text: str) -> list[Stated[Practical]]:
    return _stated(text, _patterns().practical)


def certificates(text: str) -> list[Stated[str]]:
    return _stated(text, _patterns().certificates)
