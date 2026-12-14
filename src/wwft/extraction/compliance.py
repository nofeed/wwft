"""Wording an Italian ad may not lawfully use, and an ad asking the candidate to pay (finding 19)."""

import re
from functools import cache
from itertools import islice
from typing import NamedTuple, cast, get_args

from wwft.extraction.models import Compliance, Contract, Stated
from wwft.extraction.requirements import CLAUSE_END, clause_bounds
from wwft.extraction.vocabulary import any_of, any_spelling, named_groups, negator_before, vocabulary

ADULT = 18  # an age of 18 alone is the legal age to work, not a limit
AGE_GAP = 25  # the most characters between the age wording and the number
MENTIONS = 20
CONFIDENCE = 0.9


class _Patterns(NamedTuple):
    wording: re.Pattern[str]
    age: re.Pattern[str]


@cache
def _patterns() -> _Patterns:
    words, profile = vocabulary().compliance, vocabulary().profile
    phrases = {
        issue: any_spelling(getattr(words, issue)) for issue in get_args(Compliance) if issue != "age_limit"
    }
    years, experience = any_of(profile.years), any_of(profile.experience)
    return _Patterns(
        wording=re.compile(rf"(?<!\w)(?:{named_groups(phrases)})(?!\w)", re.IGNORECASE),
        # "età massima 29 anni", "età compresa tra i 20 e i 35 anni"; never "max 10 anni di esperienza".
        age=re.compile(
            rf"(?<!\w)(?:{any_spelling(words.age_limit)})[^\d.;\n]{{0,{AGE_GAP}}}?(?P<low>\d{{2}})"
            rf"(?:\s*(?:-|–|e|a)\s*(?:i\s+)?(?P<top>\d{{2}}))?\s*(?:{years})(?!\w)"
            rf"(?!\s+(?:di\s+|d['’]\s*)?(?:{experience}))",
            re.IGNORECASE,
        ),
    )


def compliance_issues(text: str, contracts: list[Contract]) -> list[Stated[Compliance]]:
    """Each issue once, quoting its clause, unless a negator goes before it. An age limit counts only outside
    apprenticeship, which the law ties to an age; 18 alone is no limit."""
    patterns = _patterns()
    mentions = [(cast(Compliance, m.lastgroup), m) for m in islice(patterns.wording.finditer(text), MENTIONS)]
    if not any(contract.value == "apprenticeship" for contract in contracts):
        ages = islice(patterns.age.finditer(text), MENTIONS)
        mentions += [("age_limit", m) for m in ages if m["top"] or int(m["low"]) > ADULT]
    found: dict[Compliance, str] = {}
    for issue, mention in sorted(mentions, key=lambda item: item[1].start()):
        if issue not in found and not negator_before(text, mention.start()):
            left, right = clause_bounds(text, mention.start(), mention.end(), CLAUSE_END)
            found[issue] = text[left:right].strip()
    return [Stated(value=issue, quote=quote, confidence=CONFIDENCE) for issue, quote in found.items()]
