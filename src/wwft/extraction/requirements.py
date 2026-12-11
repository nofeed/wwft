"""Skills a listing names, each marked required, desirable, example or unknown by the words around it."""

import re
from bisect import bisect_right
from functools import cache
from typing import Literal

from wwft.claims import normalize
from wwft.extraction.models import Requirement, Skill
from wwft.extraction.vocabulary import (
    OPTIONAL_WORDS,
    PROSE_SKILLS,
    REQUIRED_END,
    REQUIRED_START,
    REQUIRED_WORDS,
    TECH_AFTER,
    TECH_BEFORE,
)
from wwft.packs import RoleFamily, all_families, family_hits, installed_packs, with_subfamilies
from wwft.skills import display, skill_spans, taxonomy

_APOSTROPHE = "['’]"
_DESIRABLE_WORDS = OPTIONAL_WORDS
_DESIRABLE = re.compile(_DESIRABLE_WORDS, re.IGNORECASE)
_DESIRABLE_AFTER = re.compile(rf"^[^\n.;]{{0,25}}?(?:{_DESIRABLE_WORDS})(?!\w)", re.IGNORECASE)
_DESIRABLE_BEFORE = re.compile(rf"(?:{_DESIRABLE_WORDS})(?:\s+(?:with|in|on))?[\s:]*$", re.IGNORECASE)
_EXAMPLE = re.compile(
    r"(?:such as|e·g·?|for example|for instance|(?<!\bwe )(?<!\byou )(?<!\bwould )like|including|z·? ?b·?|"
    r"zum beispiel|ad esempio|"
    r"ad es·|come|tipo)\s*:?\s*",
    re.IGNORECASE,
)
_LIST_WORDS = frozenset({"and", "or", "und", "oder", "e", "o", "&", "/", "plus", "etc"})
_REQUIRED_CUE = re.compile(
    rf"(?:{REQUIRED_WORDS})(?! for (?:the|our|an?) (?!role\b|position\b|job\b|post\b)\w)|"
    r"you(?:['’]ll)? (?:have|know|bring|need|should|must|are)\b|candidates? (?:must|should|has|have)\b|"
    r"your (?:experience|knowledge|skills)|\bhai\b|\bdevi\b|du (?:hast|bringst)|sie (?:haben|bringen)",
    re.IGNORECASE,
)
_DUTIES = re.compile(
    rf"responsibilit\w*|what you(?:{_APOSTROPHE}ll| will) (?:do|be doing)|duties|your role|the role|"
    rf"il ruolo|cosa farai|"
    r"aufgaben|principali attività|tipologia attività|mansion\w*|your impact|deine rolle|"
    r"about the role|key tasks|"
    r"lo que harás|you will:|position:|what you(?:['’]ll)? be doing",
    re.IGNORECASE,
)
_ABOUT = re.compile(
    r"about us|about the company|who we are|our story|company overview|chi siamo|la nostra azienda|"
    r"über uns|wer wir sind|qui sommes-nous",
    re.IGNORECASE,
)
_HEADING_CHARS = 70
_BULLETS = " \t-•*#·●○▪"
_REQUIRED_HEADING = re.compile(
    rf"{REQUIRED_START.pattern}|what we(?:{_APOSTROPHE}re| are) looking for|who we look for|"
    rf"what we look for|what you will need|"
    r"lo que estamos buscando|^[\W_]*skills?\b|you(?:['’]ll)? have\b|you bring|must[- ]have",
    re.IGNORECASE,
)
_HEADING_KINDS = (
    ("required", _REQUIRED_HEADING),
    ("desirable", _DESIRABLE),
    ("other", _DUTIES),
    ("other", REQUIRED_END),
    ("other", _ABOUT),
)
_CLAUSE_END = re.compile(r"[.;\n•]|\s-\s")
CLAUSE_REACH = 250
MENTIONS_PER_SKILL = 20
_LIST_GAP = 70
_ABBREVIATION = re.compile(r"\b(?:e\.g|i\.e|z\.\s?B|ad es|etc)\.", re.IGNORECASE)
CONFIDENCE = {"required": 0.85, "desirable": 0.8, "example": 0.8, "unknown": 0.7}
_ORDER = ("required", "desirable", "example", "unknown")


_TITLE_ROLE_WORDS = re.compile(
    r"\b(?:developers?|dev|engineers?|programmator[ei]|sviluppator[ei]|sviluppatric[ei]"
    r"|back ?end|front ?end|full ?stack)\b"
)


@cache
def _families() -> list[RoleFamily]:
    return all_families(installed_packs())


def is_tech_title(title: str) -> bool:
    """Whether a title names a developer role or an IT family, so its stack words are requirements."""
    it_ids = with_subfamilies(["it"], _families())
    return bool(_TITLE_ROLE_WORDS.search(normalize(title))) or any(
        f in it_ids for _, f, _ in family_hits(title, _families())
    )


def blank(text: str, company: str | None) -> str:
    if not company:
        return text
    return re.sub(rf"(?<!\w){re.escape(company)}(?!\w)", lambda m: " " * len(m[0]), text, flags=re.IGNORECASE)


def headings(text: str) -> list[tuple[int, str]]:
    """Where a heading starts a required, desirable or duties part: a short line, or a label before ":"."""
    marks: list[tuple[int, str]] = []
    offset = 0
    for line in text.split("\n"):
        indent = len(line) - len(line.lstrip(_BULLETS))
        found: dict[int, str] = {}
        for kind, pattern in _HEADING_KINDS:
            for match in pattern.finditer(line):
                if (match.start() <= indent and len(line.strip()) <= _HEADING_CHARS) or line[
                    match.end() : match.end() + 1
                ] == ":":
                    found.setdefault(match.start(), kind)
        marks += [(offset + position, kind) for position, kind in found.items()]
        offset += len(line) + 1
    return sorted(marks)


def section_at(marks: list[tuple[int, str]], position: int) -> Requirement | Literal["other"] | None:
    """The part of the listing a position falls in: the last heading at or before it, None before any."""
    index = bisect_right(marks, (position, "\U0010ffff"))
    return marks[index - 1][1] if index else None  # type: ignore[return-value]


def clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """Where the clause around a span begins and ends, looking at most CLAUSE_REACH characters each way."""
    low = max(0, start - CLAUSE_REACH)
    left = max((m.end() for m in _CLAUSE_END.finditer(text, low, start)), default=low)
    right = _CLAUSE_END.search(text, end, end + CLAUSE_REACH)
    return left, right.start() if right else min(len(text), end + CLAUSE_REACH)


def _is_example(text: str, left: int, start: int) -> bool:
    """Whether the mention is an item of a list an "e.g." or "such as" introduces, and nothing else."""
    markers = list(_EXAMPLE.finditer(text, left, start))
    if not markers:
        return False
    between = text[markers[-1].end() : start]
    return len(between) <= _LIST_GAP and all(
        word.lower() in _LIST_WORDS or word.isupper() or word[:1].isupper() or not word.isalpha()
        for word in re.findall(r"[^\s,()]+", between)
    )


def _mention(text: str, masked: str, marks: list[tuple[int, str]], start: int, end: int) -> Requirement:
    left, right = clause_bounds(masked, start, end)
    if _is_example(masked, left, start):
        return "example"
    if _DESIRABLE_AFTER.search(text[end : end + 40]) or _DESIRABLE_BEFORE.search(
        text[max(left, start - 25) : start]
    ):
        return "desirable"
    heading = section_at(marks, start)
    if heading == "other":
        return "required" if _REQUIRED_CUE.search(masked, left, right) else "unknown"
    if heading in ("required", "desirable"):
        return heading
    return "required" if _REQUIRED_CUE.search(masked, left, right) else "unknown"


_TECH_BEFORE = re.compile(TECH_BEFORE, re.IGNORECASE)
_TECH_AFTER = re.compile(TECH_AFTER, re.IGNORECASE)
_SEPARATORS = re.compile(r"[\s,/&|·;:+-]*(?:(?:and|or|e|und|oder)[\s,/&|]*)?")


def _in_tech_context(text: str, spans: list[tuple[str, int, int]], at: int) -> bool:
    """Whether a mention of a skill that is also a common word sits beside tech wording or other skills."""
    skill_id, start, end = spans[at]
    before = spans[at - 1] if at else None
    after = spans[at + 1] if at + 1 < len(spans) else None
    return bool(
        _TECH_BEFORE.search(text[max(0, start - 8) : start])
        or _TECH_AFTER.match(text[end : end + 20])
        or (before and before[0] != skill_id and _SEPARATORS.fullmatch(text[before[2] : start]))
        or (after and after[0] != skill_id and _SEPARATORS.fullmatch(text[end : after[1]]))
    )


def _strongest(kinds: list[Requirement]) -> Requirement:
    return min(kinds, key=_ORDER.index)


def skills(title: str, description: str, company: str | None) -> list[Skill]:
    """Every taxonomy skill the listing names; one with a quote per skill, the strongest marker wins."""
    text = blank(f"{title}\n{description}", company)
    boundary = len(title)
    masked = _ABBREVIATION.sub(lambda m: m[0].replace(".", "·"), text)
    marks = headings(text)
    tech_title = is_tech_title(blank(title, company))
    kinds: dict[str, list[Requirement]] = {}
    quotes: dict[str, str] = {}
    spans = skill_spans(text)
    for at, (skill_id, start, end) in enumerate(spans):
        if skill_id in PROSE_SKILLS and not _in_tech_context(text, spans, at):
            continue
        in_title = end <= boundary
        if len(kinds.get(skill_id, ())) >= MENTIONS_PER_SKILL:
            continue
        kind: Requirement = (
            ("required" if tech_title and taxonomy()[skill_id].stack else "unknown")
            if in_title
            else _mention(text, masked, marks, start, end)
        )
        kinds.setdefault(skill_id, []).append(kind)
        quotes.setdefault(skill_id, text[start:end])
    return [
        Skill(
            id=skill_id,
            name=display(skill_id),
            quote=quotes[skill_id],
            requirement=(kind := _strongest(found)),
            confidence=CONFIDENCE[kind],
        )
        for skill_id, found in kinds.items()
    ]


def primary_stack(found: list[Skill]) -> list[Skill]:
    """The languages and platforms the listing requires."""
    return [s for s in found if s.requirement == "required" and taxonomy()[s.id].stack]
