"""Wording an Italian ad may not lawfully use, and an ad asking the candidate to pay (finding 19)."""

import re
from functools import cache
from itertools import islice
from typing import NamedTuple, cast, get_args

from wwft.extraction.models import Compliance, Contract, Stated
from wwft.extraction.requirements import CLAUSE_END, clause_bounds
from wwft.extraction.vocabulary import any_of, any_spelling, named_groups, negator_before, vocabulary

ADULT = 18  # a minimum age of 18 is the legal age to work, not a limit
AGE_GAP = 10  # "età compresa tra i 20", never "massima qualità da 30 anni"
UNDER = "under"  # the one age word that needs no unit ("under 30")
_NUMBER = (
    r"(?:(?:tra|fra)[ \t]+(?:i[ \t]+)?)?(?P<low>\d{2})"
    r"(?:[ \t]*(?:-|–|ed|e|a)[ \t]*(?:i[ \t]+)?(?P<top>\d{2}))?"
)
MENTIONS = 20
CONFIDENCE = 0.9


class _Patterns(NamedTuple):
    wording: re.Pattern[str]
    age: re.Pattern[str]
    minimum: re.Pattern[str]


@cache
def _patterns() -> _Patterns:
    found = vocabulary()
    words, years, experience = found.compliance, any_of(found.profile.years), any_of(found.profile.experience)
    phrases = {
        issue: any_spelling(getattr(words, issue)) for issue in get_args(Compliance) if issue != "age_limit"
    }
    return _Patterns(
        wording=re.compile(rf"(?<!\w)(?:{named_groups(phrases)})(?!\w)", re.IGNORECASE),
        # "età massima 29 anni", "giovani tra i 18 e i 29 anni", "età max anni 35", "under 30"; a number of
        # years followed by experience ("max 10 anni di esperienza") is no age.
        age=re.compile(
            rf"(?<!\w)(?P<word>{found.ages})(?!\w)(?![ \t]+(?:{any_of(words.not_limit)})(?!\w))"
            rf"[^\d.;\n]{{0,{AGE_GAP}}}?(?:(?P<before>{years})[ \t]+)?{_NUMBER}"
            rf"(?:[ \t]*(?P<after>{years})(?!\w)(?![ \t]+(?:di[ \t]+|d['’][ \t]*)(?:{experience})))?"
            r"(?![\d%])",
            re.IGNORECASE,
        ),
        minimum=re.compile(rf"(?<!\w)(?:{any_spelling(words.minimum)})(?!\w)", re.IGNORECASE),
    )


def _age_limit(found: re.Match[str]) -> bool:
    """An age in years ("under" needs no unit), unless a lone minimum of 18."""
    if not (found["before"] or found["after"] or found["word"].lower() == UNDER):
        return False
    lone_adult = not found["top"] and int(found["low"]) == ADULT
    return not (lone_adult and _patterns().minimum.search(found[0]))


def compliance_issues(text: str, contracts: list[Contract]) -> list[Stated[Compliance]]:
    """Each issue once, quoting its clause, unless a negator goes before it. An age limit counts only outside
    apprenticeship, which the law ties to an age."""
    patterns = _patterns()
    mentions = [(cast(Compliance, m.lastgroup), m) for m in islice(patterns.wording.finditer(text), MENTIONS)]
    if not any(contract.value == "apprenticeship" for contract in contracts):
        ages = islice(patterns.age.finditer(text), MENTIONS)
        mentions += [("age_limit", m) for m in ages if _age_limit(m)]
    found: dict[Compliance, str] = {}
    for issue, mention in sorted(mentions, key=lambda item: item[1].start()):
        if issue not in found and not negator_before(text, mention.start()):
            left, right = clause_bounds(text, mention.start(), mention.end(), CLAUSE_END)
            found[issue] = text[left:right].strip()
    return [Stated(value=issue, quote=quote, confidence=CONFIDENCE) for issue, quote in found.items()]
