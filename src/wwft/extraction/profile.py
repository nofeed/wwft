"""What a listing says about the person: stated level, years asked for, inferred level."""

import re
from collections.abc import Iterable, Mapping
from functools import cache
from itertools import islice
from typing import NamedTuple, cast, get_args

from wwft.companies import without_company
from wwft.extraction.models import Inferred, Stated
from wwft.extraction.requirements import BULLETS, CLAUSE_END, clause_bounds, headings, section_at
from wwft.extraction.vocabulary import any_of, named_groups, negator_before, vocabulary
from wwft.packs import Seniority, installed_packs

_WORD = r"(?<![\w-]){}(?![\w-])"
_LEVEL_WORDS: dict[Seniority, str] = {
    # "Stage" is intern closing the title, before ":" or ")", or opening it before a separator.
    "intern": r"intern|internship|werkstudent(?:in)?|working student|praktikant(?:in)?|praktikum|"
    r"stage(?=\s*(?:[):]|$))|^\s*stage(?=\s*(?:[-–|(]))",
    "entry": r"entry[- ]level|new grad(?:uate)?",
    "junior": r"junior|jr\.?",
    "mid": r"mid[- ]level|midlevel",
    "senior": r"senior|sr\.?|sénior",
    "lead": r"lead(?! generation)",
    "director": r"director|head of",
    "executive": r"chief(?=(?:\s+[\w&-]+){0,3}?\s+officer\b|\s+executive\b)|vp|vice[- ]president",
}
# Role words name a function, not a level: they only suggest one (ruling b, 11 Dec).
_ROLE_WORDS: dict[Seniority, str] = {"lead": r"supervisor|(?:team|shift)[- ]lead(?:er)?"}
# Duty wording, read only in the duties and requirements parts.
_DUTY_WORDS: dict[Seniority, str] = {
    "senior": r"mentor(?:ing)?(?:\s+(?:and|or)\s+\w+)?\s+"
    r"(?:others|(?:more\s+)?junior|colleagues|team members|\w+\s+engineers)",
    "lead": r"(?:lead|manage) a team of",
}
# A level word after these names whom the job reports to, not its own level (rulings, 13 and 14 Dec); a boss
# is never early-career, so "alla prima esperienza" still states entry.
_REPORTING = r"reporting to|to the|for the"
_DUTY_PARTS = ("required", "duties")
# An assistant's title names the boss's level, not its own; its own grade counts (rulings, 12 and 14 Dec).
_ASSISTANTS = r"assistant|secretary|pa|ea"
_EARLY: tuple[Seniority, ...] = ("intern", "entry", "junior")
_MANAGEMENT: tuple[Seniority, ...] = ("manager", "director", "executive")
_ASSISTED: tuple[Seniority, ...] = ("lead", *_MANAGEMENT)
_LEVEL_LABEL = r"(?:(?:seniority|job|experience|career)\s+)?level|seniority"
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
    levels: re.Pattern[str]
    roles: re.Pattern[str]
    evidence: re.Pattern[str]
    duties: re.Pattern[str]
    # Title words that hold a level word yet state no level of their own.
    not_levels: re.Pattern[str]
    assistants: re.Pattern[str]
    level_label: re.Pattern[str]
    period_experience: re.Pattern[str]
    experience_words: re.Pattern[str]
    age: re.Pattern[str]
    company_age: re.Pattern[str]
    company_history: re.Pattern[str]


def _by_level(core: Mapping[Seniority, str], pack: Mapping[Seniority, list[str]]) -> dict[Seniority, str]:
    """Each level's words, highest level first, so "direttore generale" is read before "direttore"."""
    return {
        level: f"{core.get(level, '(?!)')}|{any_of(pack.get(level, []))}"
        for level in reversed(get_args(Seniority))
        if level in core or level in pack
    }


def _word(spelled: str) -> re.Pattern[str]:
    return re.compile(_WORD.format(f"(?:{spelled})"), re.IGNORECASE)


@cache
def _patterns() -> _Patterns:
    """Core's words and the installed packs'."""
    found = vocabulary()
    words = found.profile
    ages = any_of(word for pack in installed_packs() for word in pack.age_words)
    base = _by_level(_LEVEL_WORDS, words.levels)
    entry = f"{base['entry']}|{any_of(words.evidence.get('entry', []))}"
    # "Anche alla prima esperienza": first-timers are welcome too, so the job is junior (ruling, 14 Dec).
    welcome = rf"(?:{any_of(words.welcome_too)})\s+(?:[\w']+\s+){{0,2}}?(?:{entry})"
    levels = {**base, "junior": f"{base['junior']}|{welcome}"}
    roles = _by_level(_ROLE_WORDS, words.roles)
    later = "|".join(words for level, words in base.items() if level not in _EARLY)
    return _Patterns(
        levels=_word(named_groups(levels)),
        roles=_word(named_groups(roles)),
        evidence=_word(named_groups(_by_level({"junior": welcome}, words.evidence))),
        duties=_word(named_groups(_by_level(_DUTY_WORDS, words.duties))),
        not_levels=_word(
            f"{'|'.join(roles.values())}|{any_of(words.not_levels)}|"
            rf"(?:{_REPORTING}|{any_of(words.reporting)})(?:\s+|(?<='))(?:the\s+)?(?:{later})"
        ),
        assistants=_word(f"{_ASSISTANTS}|{any_of(words.assistants)}"),
        level_label=re.compile(
            rf"^[{re.escape(BULLETS)}\d.)]*(?:{_LEVEL_LABEL}|{any_of(words.level_labels)})\s*[:\-]\s*([A-Za-z-]+)",
            re.IGNORECASE | re.MULTILINE,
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


def _named(matches: Iterable[re.Match[str]]) -> dict[Seniority, str]:
    """Each level the matches name, with the first words naming it."""
    found: dict[Seniority, str] = {}
    for match in matches:
        found.setdefault(cast(Seniority, match.lastgroup), match[0].strip())
    return found


def _one_level(found: dict[Seniority, str]) -> tuple[Seniority, str] | None:
    """The highest management level named (none beside an early-career level), else the one level
    (senior beats lead); two others give none."""
    if top := [level for level in _MANAGEMENT if level in found]:
        return None if found.keys() & set(_EARLY) else (top[-1], found[top[-1]])
    if set(found) == {"senior", "lead"}:
        return "senior", found["senior"]
    return next(iter(found.items())) if len(found) == 1 else None


def _wording(text: str) -> dict[Seniority, str]:
    """Levels the ad's wording suggests: not after a negator; duty wording only in duties and requirements."""
    patterns, marks = _patterns(), headings(text)
    found = [
        *patterns.evidence.finditer(text),
        *(m for m in patterns.duties.finditer(text) if section_at(marks, m.start()) in _DUTY_PARTS),
    ]
    named = _named(m for m in found if not negator_before(text, m.start()))
    if "entry" in named:  # "Neolaureati, anche alla prima esperienza": the lowest early level wins (14 Dec)
        named.pop("junior", None)
    return named


def _conflicting(found: dict[Seniority, str]) -> bool:
    """An early-career level beside a later one ("alla prima esperienza" and mentoring)."""
    early = found.keys() & set(_EARLY)
    return bool(early) and bool(found.keys() - early)


def seniority_stated(title: str, text: str, company: str | None) -> Stated[Seniority] | None:
    """A level word in the title, or else a "Level:" label in the text.

    An assistant's title states no management or lead level; an ad whose wording suggests both an early and a
    later level states none.
    """
    patterns = _patterns()
    bare = without_company(title, company)
    if _conflicting(_wording(text)):
        return None
    masks = [m.span() for m in patterns.not_levels.finditer(bare)]
    masked = set(_ASSISTED) if patterns.assistants.search(bare) else set()

    def own(matches: Iterable[re.Match[str]]) -> dict[Seniority, str]:
        return _named(m for m in matches if m.lastgroup not in masked)

    # A level word inside a role word states nothing ("Direttore Lavori").
    found = own(
        m
        for m in patterns.levels.finditer(bare)
        if not any(a <= m.start() and m.end() <= b for a, b in masks)
    )
    if not found and (label := patterns.level_label.search(text)):
        found = own(patterns.levels.finditer(label[1]))
    level = _one_level(found)
    return Stated(value=level[0], quote=level[1], confidence=CONFIDENCE) if level else None


def experience(text: str) -> Experience | None:
    """(minimum years, top of a range, clause) the ad requires; None when absent or contradictory."""
    asked: dict[int, tuple[int | None, str]] = {}
    marks = headings(text)
    patterns, optional = _patterns(), vocabulary().optional
    for match in islice(patterns.period_experience.finditer(text), EXPERIENCE_MENTIONS):
        left, right = clause_bounds(text, match.start(), match.end(), CLAUSE_END)
        clause = text[left:right].strip()
        part = section_at(marks, match.start())
        asked_for = patterns.experience_words.search(clause) or part == "required"
        if (
            patterns.company_age.search(text[max(0, match.start() - 12) : match.start()])
            or not asked_for
            or part in ("duties", "other")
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
    """A role word in the title, else wording in the ad (unless it conflicts), else the years asked; quoting
    what agrees."""
    wording = _wording(text)
    evidence = [
        _named(_patterns().roles.finditer(without_company(title, company))),
        {} if _conflicting(wording) else wording,
        _by_years(years),
    ]
    level = _one_level(next((found for found in evidence if found), {}))
    if not level:
        return None
    quotes = [found[level[0]] for found in evidence if level[0] in found]
    return Inferred(value=level[0], quotes=quotes, confidence=INFERRED_CONFIDENCE)
