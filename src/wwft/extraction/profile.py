"""What a listing says about the person: stated level, years asked for, level inferred from them."""

import re
from functools import cache
from itertools import islice
from typing import NamedTuple

from wwft.extraction.models import Inferred, Seniority, Stated
from wwft.extraction.requirements import clause_bounds, headings, section_at
from wwft.extraction.vocabulary import any_of, vocabulary
from wwft.packs import installed_packs
from wwft.rank import without_company

_WORD = r"(?<![\w-]){}(?![\w-])"
_LEVEL_WORDS: dict[Seniority, str] = {
    "intern": r"intern|internship|werkstudent(?:in)?|working student|praktikant(?:in)?|praktikum",
    "junior": r"junior|jr\.?|entry[- ]level",
    "mid": r"mid[- ]level|midlevel",
    "senior": r"senior|sr\.?|sénior",
    "lead": r"lead(?! generation)|tech lead|team lead",
}
_LEVEL_LABEL = r"seniority|level"
_YEARS = r"years?|yrs?|jahre?n?|ans?"
_EXPERIENCE_WORDS = r"experien|erfahrung|expérience|praxis|track record"
_AGE = r"under|aged?|years? old"
_COMPANY_AGE = r"over|more than|mehr als"
_COMPANY_HISTORY = (
    r"(?:our|the) (?:company|firm|group|agency)|\bwe(?:['’]ve| have| are| were)\b|\bsince (?:\d{4}|\w+ ago)|"
    r"founded|established|history|gegründet|unser(?:e|em)? (?:firma|unternehmen)|"
    r"in the (?:market|industry|business)|am markt|\bha \d+ anni"
)
type Experience = tuple[int, int | None, str]
OPTIONAL_REACH = 25
AGE_REACH = 30
EXPERIENCE_MENTIONS = 100
CONFIDENCE = 0.85
INFERRED_CONFIDENCE = 0.6


class _Patterns(NamedTuple):
    levels: dict[Seniority, re.Pattern[str]]
    level_label: re.Pattern[str]
    period_experience: re.Pattern[str]
    experience_words: re.Pattern[str]
    age: re.Pattern[str]
    company_age: re.Pattern[str]
    company_history: re.Pattern[str]


@cache
def _patterns() -> _Patterns:
    """Core's words and the installed packs'."""
    found = vocabulary()
    words = found.profile
    level_words = _LEVEL_WORDS | {"intern": f"{_LEVEL_WORDS['intern']}|{any_of(words.intern)}"}
    ages = any_of(word for pack in installed_packs() for word in pack.age_words)
    return _Patterns(
        levels={
            level: re.compile(_WORD.format(f"(?:{spelled})"), re.IGNORECASE)
            for level, spelled in level_words.items()
        },
        level_label=re.compile(
            rf"(?:{_LEVEL_LABEL}|{any_of(words.level_labels)})\s*[:\-]\s*([A-Za-z-]+)", re.IGNORECASE
        ),
        period_experience=re.compile(
            r"(?:(?P<n>\d{1,2})(?:(?:\s?[-–/]\s?|\s+(?:to|bis|a)\s+)(?P<m>\d{1,2}))?\s?\+?|(?P<word>un|one|"
            rf"ein|einem))\s*(?:{_YEARS}|{any_of(words.years)})(?![a-z])",
            re.IGNORECASE,
        ),
        experience_words=re.compile(
            rf"{_EXPERIENCE_WORDS}|{any_of(words.experience)}|{found.required_words}", re.IGNORECASE
        ),
        age=re.compile(rf"(?<!\w)(?:{_AGE}|{ages})(?!\w)", re.IGNORECASE),
        company_age=re.compile(rf"(?:{_COMPANY_AGE}|{any_of(words.company_age)})\s+$", re.IGNORECASE),
        company_history=re.compile(rf"{_COMPANY_HISTORY}|{any_of(words.company_history)}", re.IGNORECASE),
    )


def seniority_stated(title: str, text: str, company: str | None) -> Stated[Seniority] | None:
    """A level word in the title (or a "Level:" label); two different levels state none."""
    bare = without_company(title, company)
    levels = _patterns().levels
    found = {level: m[0] for level, p in levels.items() if (m := p.search(bare))}
    if len(found) == 2 and set(found) == {"senior", "lead"}:
        del found["lead"]
    if not found:
        label = _patterns().level_label.search(text)
        found = {level: m[0] for level, p in levels.items() if label and (m := p.fullmatch(label[1]))}
    if len(found) != 1:
        return None
    ((level, quote),) = found.items()
    return Stated(value=level, quote=quote, confidence=CONFIDENCE)


def experience(text: str) -> Experience | None:
    """(minimum years, top of a range, clause) the ad requires; None when absent or contradictory."""
    asked: dict[int, tuple[int | None, str]] = {}
    marks = headings(text)
    patterns, optional = _patterns(), vocabulary().optional
    for match in islice(patterns.period_experience.finditer(text), EXPERIENCE_MENTIONS):
        left, right = clause_bounds(text, match.start(), match.end())
        clause = text[left:right].strip()
        part = section_at(marks, match.start())
        asked_for = patterns.experience_words.search(clause) or part == "required"
        if (
            patterns.company_age.search(text[max(0, match.start() - 12) : match.start()])
            or not asked_for
            or part == "other"
            or patterns.company_history.search(clause)
            or patterns.age.search(text[max(left, match.start() - AGE_REACH) : match.end() + AGE_REACH])
            or optional.search(text[left : min(right, match.end() + OPTIONAL_REACH)])
        ):
            continue
        low = int(match["n"]) if match["n"] else 1
        top = int(match["m"]) if match["m"] else None
        asked.setdefault(low, (top, clause))
    if len(asked) != 1:
        return None
    ((low, (top, clause)),) = asked.items()
    return low, top, clause


def min_experience_years(found: Experience | None) -> Stated[int] | None:
    return Stated(value=found[0], quote=found[2], confidence=CONFIDENCE) if found else None


def seniority_inferred(found: Experience | None) -> Inferred | None:
    """1 year is junior, 2 to 4 mid, 5 or more senior; a range reaching a higher level states none."""
    if not found:
        return None
    low, top, clause = found
    level: Seniority = "junior" if low < 2 else "mid" if low < 5 else "senior"
    if top is not None and top >= 5 > low:
        return None
    return Inferred(value=level, quotes=[clause], confidence=INFERRED_CONFIDENCE)
