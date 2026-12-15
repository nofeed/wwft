"""Practical requirements (a driving licence, shifts, travel, a certificate): flags with their quote, never
skills, so skill fit does not count them twice (ruling 15, 11 Dec)."""

import re
from functools import cache
from typing import NamedTuple, get_args

from wwft.extraction.models import Practical, Stated
from wwft.extraction.vocabulary import first_mentions, negator_before, vocabulary, whole_words

CONFIDENCE = 0.9


class _Patterns(NamedTuple):
    practical: dict[Practical, re.Pattern[str]]
    certificates: dict[str, re.Pattern[str]]


@cache
def _patterns() -> _Patterns:
    words = vocabulary().practical
    return _Patterns(
        practical={value: whole_words(getattr(words, value)) for value in get_args(Practical)},
        certificates={name: whole_words(listed) for name, listed in words.certificates.items()},
    )


def practical(text: str) -> list[Stated[Practical]]:
    return first_mentions(text, _patterns().practical, CONFIDENCE, negator_before)


def certificates(text: str) -> list[Stated[str]]:
    return first_mentions(text, _patterns().certificates, CONFIDENCE, negator_before)
