"""What a listing says about the person: stated level, years asked for, inferred level, contract."""

import re
from collections.abc import Mapping
from functools import cache
from itertools import islice
from typing import NamedTuple, cast, get_args

from wwft.extraction.models import Contract, ContractType, Inferred, Stated
from wwft.extraction.requirements import clause_bounds, headings, section_at
from wwft.extraction.vocabulary import any_of, vocabulary
from wwft.packs import Seniority, installed_packs
from wwft.rank import without_company

_WORD = r"(?<![\w-]){}(?![\w-])"
_LEVEL_WORDS: dict[Seniority, str] = {
    "intern": r"intern|internship|werkstudent(?:in)?|working student|praktikant(?:in)?|praktikum|"
    r"stage(?=\s*(?:[):]|$))",
    "entry": r"entry[- ]level|new grad(?:uate)?",
    "junior": r"junior|jr\.?",
    "mid": r"mid[- ]level|midlevel",
    "senior": r"senior|sr\.?|sénior",
    "lead": r"(?<!team )lead(?! generation)|tech lead",
    "director": r"director|head of",
    "executive": r"chief|vp|vice[- ]president",
}
# Role words name a function, not a level: they only suggest one (ruling b, 11 Dec).
_ROLE_WORDS: dict[Seniority, str] = {"lead": r"supervisor|team lead(?:er)?"}
_EVIDENCE_WORDS: dict[Seniority, str] = {
    "senior": r"mentor(?:ing)?(?:\s+(?:and|or)\s+\w+)?\s+"
    r"(?:others|(?:more\s+)?junior|colleagues|team members|\w+\s+engineers)",
}
_MANAGEMENT: tuple[Seniority, ...] = ("manager", "director", "executive")
_LEVEL_LABEL = r"(?<![\w-])(?:seniority|level)"
_YEARS = r"years?|yrs?|jahre?n?|ans?"
_EXPERIENCE_WORDS = r"experien|erfahrung|expérience|praxis|track record"
_AGE = r"under|aged?|years? old"
_COMPANY_AGE = r"over|more than|mehr als"
_COMPANY_HISTORY = (
    r"(?:our|the) (?:company|firm|group|agency)|\bwe(?:['’]ve| have| are| were)\b|\bsince (?:\d{4}|\w+ ago)|"
    r"founded|established|history|gegründet|unser(?:e|em)? (?:firma|unternehmen)|"
    r"in the (?:market|industry|business)|am markt|\bha \d+ anni"
)
# Freelance and B2B wording stay two patterns, so an ad naming both still states none (T3 decides).
_CONTRACT_WORD_LISTS: tuple[tuple[ContractType, str], ...] = (
    (
        "permanent",
        r"unbefristet\w*|tempo indeterminato|\bpermanent(?:,)? (?:contract|position|role|employment|"
        r"basis|employee)\b|"
        r"full[ -]time,? permanent|\bCDI\b|durée indéterminée|(?<=Contract: )permanent",
    ),
    (
        "fixed_term",
        r"fixed[- ]term|tempo determinato|(?<![a-z])befristet\w*|\bCDD\b|"
        r"(?<!\d)\d+[- ]months? contract(?! offer)|"
        r"duration: \d+(?: to \d+)? months?|durée déterminée",
    ),
    (
        "freelance_vat",
        r"freelanc\w*|independent contractor|libero professionista|"
        r"(?<![\w-])contractor(?![\w-])|"
        r"self-employed",
    ),
    (
        "freelance_vat",
        r"\bb2b (?:contract|contractor|basis|engagement|collaboration|invoice)|partita iva|\bp\.? ?iva\b",
    ),
    ("internship", r"internship|tirocinio|stage extracurriculare|stagista|praktikum"),
)
_CONTRACT_WORDS = [(kind, re.compile(words, re.IGNORECASE)) for kind, words in _CONTRACT_WORD_LISTS]
_OR_BEFORE = re.compile(r"(?:oder|or)\s+$", re.IGNORECASE)
_OR_AFTER = re.compile(r"^\s+(?:oder|or)\b|^\s+disclosure", re.IGNORECASE)
type Experience = tuple[int, int | None, str]
OPTIONAL_REACH = 25
AGE_REACH = 30
EXPERIENCE_MENTIONS = 100
CONFIDENCE = 0.85
INFERRED_CONFIDENCE = 0.6


class _Patterns(NamedTuple):
    levels: re.Pattern[str]
    roles: re.Pattern[str]
    evidence: re.Pattern[str]
    level_label: re.Pattern[str]
    period_experience: re.Pattern[str]
    experience_words: re.Pattern[str]
    age: re.Pattern[str]
    company_age: re.Pattern[str]
    company_history: re.Pattern[str]


def _by_level(core: Mapping[Seniority, str], pack: Mapping[Seniority, list[str]]) -> re.Pattern[str]:
    """A named group per level, highest first, so "direttore generale" is read before "direttore"."""
    groups = [
        f"(?P<{level}>{core.get(level, '(?!)')}|{any_of(pack.get(level, []))})"
        for level in reversed(get_args(Seniority))
        if level in core or level in pack
    ]
    return re.compile(_WORD.format(f"(?:{'|'.join(groups)})"), re.IGNORECASE)


@cache
def _patterns() -> _Patterns:
    """Core's words and the installed packs'."""
    found = vocabulary()
    words = found.profile
    ages = any_of(word for pack in installed_packs() for word in pack.age_words)
    return _Patterns(
        levels=_by_level(_LEVEL_WORDS, words.levels),
        roles=_by_level(_ROLE_WORDS, words.roles),
        evidence=_by_level(_EVIDENCE_WORDS, words.evidence),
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


def _named(pattern: re.Pattern[str], text: str) -> dict[Seniority, str]:
    """Each level the text names, with the first words naming it."""
    found: dict[Seniority, str] = {}
    for match in pattern.finditer(text):
        found.setdefault(cast(Seniority, match.lastgroup), match[0])
    return found


def _one_level(found: dict[Seniority, str]) -> tuple[Seniority, str] | None:
    """The highest management level named, else the one level (senior beats lead); two others give none."""
    if top := [level for level in _MANAGEMENT if level in found]:
        return top[-1], found[top[-1]]
    if set(found) == {"senior", "lead"}:
        return "senior", found["senior"]
    return next(iter(found.items())) if len(found) == 1 else None


def seniority_stated(title: str, text: str, company: str | None) -> Stated[Seniority] | None:
    """A level word in the title, or else a "Level:" label in the text."""
    patterns = _patterns()
    found = _named(patterns.levels, without_company(title, company))
    if not found and (label := patterns.level_label.search(text)) and patterns.levels.fullmatch(label[1]):
        found = _named(patterns.levels, label[1])
    level = _one_level(found)
    return Stated(value=level[0], quote=level[1], confidence=CONFIDENCE) if level else None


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


def _by_years(found: Experience | None) -> dict[Seniority, str]:
    """1 year is junior, 2 to 4 mid, 5 or more senior; a range reaching a higher level suggests none."""
    if not found:
        return {}
    low, top, clause = found
    if top is not None and top >= 5 > low:
        return {}
    return {"junior" if low < 2 else "mid" if low < 5 else "senior": clause}


def seniority_inferred(
    title: str, text: str, company: str | None, years: Experience | None
) -> Inferred | None:
    """A role word in the title, else duty wording, else the years asked; quoting all evidence that agrees."""
    patterns = _patterns()
    evidence = [
        _named(patterns.roles, without_company(title, company)),
        _named(patterns.evidence, text),
        _by_years(years),
    ]
    level = _one_level(next((found for found in evidence if found), {}))
    if not level:
        return None
    quotes = list(dict.fromkeys(found[level[0]] for found in evidence if level[0] in found))
    return Inferred(value=level[0], quotes=quotes, confidence=INFERRED_CONFIDENCE)


def _alternative(text: str, match: re.Match[str]) -> bool:
    before = text[max(0, match.start() - 8) : match.start()]
    return bool(_OR_BEFORE.search(before) or _OR_AFTER.match(text[match.end() : match.end() + 14]))


def _stated_match(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    """The first mention of a type, unless the ad also offers it as one alternative among others."""
    found = list(pattern.finditer(text))
    return None if not found or any(_alternative(text, m) for m in found) else found[0]


def contract_type(text: str) -> list[Contract]:
    """The one contract type the ad names; an ad naming two, or offering it as an alternative, states none."""
    found = [(kind, m[0]) for kind, p in _CONTRACT_WORDS if (m := _stated_match(p, text))]
    if len(found) != 1:
        return []
    ((kind, quote),) = found
    return [Contract(value=kind, quote=quote, confidence=CONFIDENCE)]
