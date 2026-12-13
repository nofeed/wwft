"""Whether a post is reserved for the protected categories of L. 68/99, or only open to them too."""

import re
from functools import cache
from typing import NamedTuple

from wwft.extraction.models import ReservedCategory, Stated
from wwft.extraction.vocabulary import any_of, vocabulary

# A sentence ends at a line break, a semicolon, or a full stop before a capital ("L. 68/99" goes on).
_SENTENCE_END = re.compile(r"[;\n]|\.\s+(?=[A-ZÀ-Ý])")
SENTENCE_REACH = 250
CONFIDENCE = 0.9


class _Patterns(NamedTuple):
    subject: re.Pattern[str]
    open_also: re.Pattern[str]
    article: re.Pattern[str]


def _spaced(words: list[str]) -> str:
    """The words literally, any spacing allowed where they have a space ("L.68/99" for "L. 68/99")."""
    return any_of(words).replace(r"\ ", r"\s*")


@cache
def _patterns() -> _Patterns:
    words = vocabulary().reserved
    return _Patterns(
        subject=re.compile(rf"(?<!\w)(?:{_spaced(words.subject)})(?!\w)", re.IGNORECASE),
        open_also=re.compile(rf"(?<!\w)(?:{_spaced(words.open_also)})", re.IGNORECASE),
        article=re.compile(rf"(?<!\w)(?:{_spaced(words.article)})\s*(?P<number>18|1)(?!\d)", re.IGNORECASE),
    )


def _sentence(text: str, start: int, end: int) -> tuple[int, int]:
    low = max(0, start - SENTENCE_REACH)
    left = max((m.end() for m in _SENTENCE_END.finditer(text, low, start)), default=low)
    right = _SENTENCE_END.search(text, end, end + SENTENCE_REACH)
    return left, right.start() if right else min(len(text), end + SENTENCE_REACH)


def reserved_category(text: str) -> Stated[ReservedCategory] | None:
    """Reserved when one mention of the law or its categories has no "rivolta anche" before it in its
    sentence; the article is 18 only when an article 18 is named and no article 1 (lean, 13 Dec)."""
    patterns = _patterns()
    restricted: list[str] = []  # the sentences of the mentions that restrict
    articles: dict[str, str] = {}  # article number -> the first sentence naming it
    open_also = None
    for mention in patterns.subject.finditer(text):
        left, right = _sentence(text, mention.start(), mention.end())
        if cue := patterns.open_also.search(text, left, mention.start()):
            open_also = open_also or text[cue.start() : mention.end()]
            continue
        sentence = text[left:right].strip()
        restricted.append(sentence)
        for article in patterns.article.finditer(sentence):
            articles.setdefault(article["number"], sentence)
    if "18" in articles and "1" not in articles:
        return Stated(value="l68_art18", quote=articles["18"], confidence=CONFIDENCE)
    if restricted:
        return Stated(value="l68_art1", quote=articles.get("1", restricted[0]), confidence=CONFIDENCE)
    return Stated(value="open_also", quote=open_also, confidence=CONFIDENCE) if open_also else None
