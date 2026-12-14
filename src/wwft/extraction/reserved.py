"""Whether a post is reserved for the protected categories of L. 68/99, or only open to them too."""

import re
from functools import cache
from typing import NamedTuple

from wwft.extraction.models import ReservedCategory, Stated
from wwft.extraction.requirements import clause_bounds
from wwft.extraction.vocabulary import any_spelling, negator_before, vocabulary

# A sentence ends at a line break, a semicolon, or a full stop before a capital ("L. 68/99" goes on).
_SENTENCE_END = re.compile(r"[;\n]|\.\s+(?=[A-ZÀ-Ý])")
_BREAK = re.compile(r"[,;:.]")
OPEN_ALSO_GAP = 40  # "rivolta anche" counts only this close before the categories
CONFIDENCE = 0.9


class _Patterns(NamedTuple):
    subject: re.Pattern[str]
    open_also: re.Pattern[str]
    restricts: re.Pattern[str]
    preference: re.Pattern[str]
    article: re.Pattern[str]


def _starts(words: list[str]) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w)(?:{any_spelling(words)})", re.IGNORECASE)


@cache
def _patterns() -> _Patterns:
    words = vocabulary().reserved
    return _Patterns(
        subject=re.compile(rf"(?<!\w)(?:{any_spelling(words.subject)})(?!\w)", re.IGNORECASE),
        open_also=_starts(words.open_also),
        restricts=_starts(words.restricts),
        preference=_starts(words.preference),
        article=re.compile(
            rf"(?<!\w)(?:{any_spelling(words.article)})\s*(?P<number>18|1)(?!\d)", re.IGNORECASE
        ),
    )


def _open_also(text: str, start: int) -> str | None:
    """The open-also wording just before a mention, up to it, with no clause break between."""
    cues = list(_patterns().open_also.finditer(text, max(0, start - 2 * OPEN_ALSO_GAP), start))
    if not cues or cues[-1].end() < start - OPEN_ALSO_GAP or _BREAK.search(text, cues[-1].end(), start):
        return None
    return text[cues[-1].start() : start]


def reserved_category(text: str) -> Stated[ReservedCategory] | None:
    """Reserved when a description sentence naming the law or its categories restricts ("riservata",
    "esclusivamente", "iscritti"), unless a negator or preference wording goes with it; the title alone is
    not enough but can name the article (ruling 14 Dec). Article 1 wins over 18 when both are named; with
    neither, the article is not stated (`l68`, Q4 14 Dec)."""
    patterns = _patterns()
    title_end = len(text.partition("\n")[0])
    restricted: list[str] = []  # the sentences of the mentions that restrict
    articles: dict[str, str] = {}  # article number -> the first sentence naming it
    open_also, opened = None, set()  # opened: the starts of sentences an open-also mention opens
    for mention in patterns.subject.finditer(text):
        left, right = clause_bounds(text, mention.start(), mention.end(), _SENTENCE_END)
        sentence = text[left:right].strip()
        if negator_before(text, mention.start()) or patterns.preference.search(sentence):
            continue
        if cue := _open_also(text, mention.start()):
            open_also = open_also or cue + mention[0]
            opened.add(left)
        elif left not in opened and (mention.start() < title_end or patterns.restricts.search(sentence)):
            if mention.start() >= title_end:
                restricted.append(sentence)
            for article in patterns.article.finditer(sentence):
                articles.setdefault(article["number"], sentence)
    if not restricted:
        return Stated(value="open_also", quote=open_also, confidence=CONFIDENCE) if open_also else None
    if "1" in articles:
        return Stated(value="l68_art1", quote=articles["1"], confidence=CONFIDENCE)
    if "18" in articles:
        return Stated(value="l68_art18", quote=articles["18"], confidence=CONFIDENCE)
    return Stated(value="l68", quote=restricted[0], confidence=CONFIDENCE)
