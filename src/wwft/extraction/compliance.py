"""Wording an Italian ad may not lawfully use, and an ad asking the candidate to pay (finding 19)."""

import re
from functools import cache
from itertools import islice
from typing import NamedTuple, cast, get_args

from wwft.extraction.models import Compliance, Contract, Stated
from wwft.extraction.requirements import clause_bounds
from wwft.extraction.vocabulary import (
    CLAUSE_END,
    any_of,
    any_spelling,
    named_groups,
    negator_before,
    vocabulary,
)

ADULT = 18  # the legal age to work: alone, it is a limit only as a maximum
AGE_GAP = 20  # "età non superiore ai 35"
_NUMBER = (
    r"(?:(?:tra|fra)[ \t]+(?:i[ \t]+)?)?(?P<low>\d{2})"
    r"(?:[ \t]*(?:-|–|/|ed|e|a)[ \t]*(?:i[ \t]+)?(?P<top>\d{2}))?"
)
MENTIONS = 20
CONFIDENCE = 0.9


class _Patterns(NamedTuple):
    wording: re.Pattern[str]
    age: re.Pattern[str]
    maximum: re.Pattern[str]
    since: re.Pattern[str]
    exempt: re.Pattern[str]


def _words(words: list[str]) -> str:
    return rf"(?<!\w)(?:{any_spelling(words)})(?!\w)"


@cache
def _patterns() -> _Patterns:
    found = vocabulary()
    words, years = found.compliance, any_of(found.profile.years)
    phrases = {
        issue: any_spelling(getattr(words, issue)) for issue in get_args(Compliance) if issue != "age_limit"
    }
    return _Patterns(
        wording=re.compile(rf"(?<!\w)(?:{named_groups(phrases)})(?!\w)", re.IGNORECASE),
        # "età 25-35", "età massima 29 anni", "giovani tra i 18 e i 29 anni", "età max anni 35", "under 30".
        age=re.compile(
            rf"(?<!\w)(?:(?P<age>{found.ages}|{any_spelling(words.young)})|(?P<bare>{any_spelling(words.no_unit)}))(?!\w)"
            rf"(?![ \t]+{_words(words.not_limit)})(?P<gap>[^\d.;\n]{{0,{AGE_GAP}}}?)"
            rf"(?:(?P<before>{years})[ \t]+)?{_NUMBER}(?:[ \t]*(?P<after>{years})(?!\w))?"
            rf"(?![\d%])(?![ \t]+{_words(words.not_age_after)})",
            re.IGNORECASE,
        ),
        maximum=re.compile(_words(words.maximum), re.IGNORECASE),
        since=re.compile(rf"{_words(words.since)}\s*$", re.IGNORECASE),
        exempt=re.compile(_words(words.exempt), re.IGNORECASE),
    )


def _age_limit(text: str, found: re.Match[str]) -> bool:
    """A number after an age word ("under 30" needs a unit or the end of its phrase). Not a lone number since
    a time ("giovani da 15 anni"), nor a lone 18 unless a maximum ("età massima 18 anni")."""
    patterns = _patterns()
    phrase_ends = not re.match(r"[ \t]*\w", text[found.end() :])
    if found["bare"] and not (found["before"] or found["after"] or phrase_ends):
        return False
    if found["top"]:
        return True
    maximum = patterns.maximum.search(found["gap"])
    return not patterns.since.search(found["gap"]) and (int(found["low"]) != ADULT or bool(maximum))


def compliance_issues(text: str, contracts: list[Contract]) -> list[Stated[Compliance]]:
    """Each issue once, quoting its clause, unless a negator goes before it. An age limit counts only outside
    apprenticeship and the exempt programmes, which the law ties to an age."""
    patterns = _patterns()
    mentions = [(cast(Compliance, m.lastgroup), m) for m in islice(patterns.wording.finditer(text), MENTIONS)]
    apprenticeship = any(contract.value == "apprenticeship" for contract in contracts)
    if not apprenticeship and not patterns.exempt.search(text):
        ages = islice(patterns.age.finditer(text), MENTIONS)
        mentions += [("age_limit", m) for m in ages if _age_limit(text, m)]
    found: dict[Compliance, str] = {}
    for issue, mention in sorted(mentions, key=lambda item: item[1].start()):
        if issue not in found and not negator_before(text, mention.start()):
            left, right = clause_bounds(text, mention.start(), mention.end(), CLAUSE_END)
            found[issue] = text[left:right].strip()
    return [Stated(value=issue, quote=quote, confidence=CONFIDENCE) for issue, quote in found.items()]
