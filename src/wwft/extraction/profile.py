"""What a listing says about the person: stated level, years asked for, level inferred from them, contract."""

import re
from functools import cache
from itertools import islice

from wwft.extraction.models import Contract, ContractType, Inferred, Seniority, Stated
from wwft.extraction.requirements import clause_bounds, headings, section_at
from wwft.extraction.vocabulary import OPTIONAL, REQUIRED_WORDS, any_of
from wwft.packs import installed_packs
from wwft.rank import without_company

_WORD = r"(?<![\w-]){}(?![\w-])"
_LEVEL_WORDS: dict[Seniority, str] = {
    "intern": r"intern|internship|stage (?:extra)?curriculare|stage (?:in|di)|(?:contratto di|in) stage|"
    r"stagista|tirocinio|tirocinante|werkstudent(?:in)?|working student|"
    r"praktikant(?:in)?|praktikum",
    "junior": r"junior|jr\.?|entry[- ]level",
    "mid": r"mid[- ]level|midlevel",
    "senior": r"senior|sr\.?|sénior",
    "lead": r"lead(?! generation)|tech lead|team lead",
}
_LEVELS = {
    level: re.compile(_WORD.format(f"(?:{words})"), re.IGNORECASE) for level, words in _LEVEL_WORDS.items()
}
_LEVEL_LABEL = re.compile(r"(?:seniority|livello|level)\s*[:\-]\s*([A-Za-z-]+)", re.IGNORECASE)
_PERIOD_EXPERIENCE = re.compile(
    r"(?:(?P<n>\d{1,2})(?:(?:\s?[-–/]\s?|\s+(?:to|bis|a)\s+)(?P<m>\d{1,2}))?\s?\+?|(?P<word>un|one|"
    r"ein|einem))\s*(?:years?|yrs?|anni|anno|jahre?n?|ans?)(?![a-z])",
    re.IGNORECASE,
)
_EXPERIENCE_WORDS = re.compile(
    rf"experien|esperienz|erfahrung|expérience|praxis|track record|{REQUIRED_WORDS}", re.IGNORECASE
)
_AGE = r"under|aged?|years? old"
_COMPANY_AGE = re.compile(r"(?:over|more than|oltre|mehr als)\s+$", re.IGNORECASE)
_COMPANY_HISTORY = re.compile(
    r"(?:our|the) (?:company|firm|group|agency)|\bwe(?:['’]ve| have| are| were)\b|\bsince (?:\d{4}|\w+ ago)|"
    r"founded|established|history|storia|gegründet|nostra azienda|unser(?:e|em)? (?:firma|unternehmen)|"
    r"in the (?:market|industry|business)|sul mercato|am markt|\bha \d+ anni",
    re.IGNORECASE,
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


@cache
def _age() -> re.Pattern[str]:
    words = any_of(word for pack in installed_packs() for word in pack.age_words)
    return re.compile(rf"(?<!\w)(?:{_AGE}|{words})(?!\w)", re.IGNORECASE)


def seniority_stated(title: str, text: str, company: str | None) -> Stated[Seniority] | None:
    """A level word in the title (or a "Level:" label); two different levels state none."""
    bare = without_company(title, company)
    found = {level: m[0] for level, p in _LEVELS.items() if (m := p.search(bare))}
    if len(found) == 2 and set(found) == {"senior", "lead"}:
        del found["lead"]
    if not found:
        label = _LEVEL_LABEL.search(text)
        found = {level: m[0] for level, p in _LEVELS.items() if label and (m := p.fullmatch(label[1]))}
    if len(found) != 1:
        return None
    ((level, quote),) = found.items()
    return Stated(value=level, quote=quote, confidence=CONFIDENCE)


def experience(text: str) -> Experience | None:
    """(minimum years, top of a range, clause) the ad requires; None when absent or contradictory."""
    asked: dict[int, tuple[int | None, str]] = {}
    marks = headings(text)
    for match in islice(_PERIOD_EXPERIENCE.finditer(text), EXPERIENCE_MENTIONS):
        left, right = clause_bounds(text, match.start(), match.end())
        clause = text[left:right].strip()
        part = section_at(marks, match.start())
        asked_for = _EXPERIENCE_WORDS.search(clause) or part == "required"
        if (
            _COMPANY_AGE.search(text[max(0, match.start() - 12) : match.start()])
            or not asked_for
            or part == "other"
            or _COMPANY_HISTORY.search(clause)
            or _age().search(text[max(left, match.start() - AGE_REACH) : match.end() + AGE_REACH])
            or OPTIONAL.search(text[left : min(right, match.end() + OPTIONAL_REACH)])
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
