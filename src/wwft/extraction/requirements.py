"""Skills a listing names, each marked required, desirable, example or unknown by the words around it."""

import re
from bisect import bisect_right
from functools import cache
from typing import Literal, NamedTuple

from wwft.claims import normalize
from wwft.companies import without_company
from wwft.extraction.models import Requirement, Skill
from wwft.extraction.vocabulary import (
    PROSE_SKILLS,
    TECH_AFTER,
    TECH_BEFORE,
    any_of,
    vocabulary,
)
from wwft.packs import RoleFamily, all_families, family_hits, installed_packs, with_subfamilies
from wwft.skills import display, skill_spans, taxonomy

_APOSTROPHE = "['’]"
_EXAMPLE = (
    r"such as|e·g·?|for example|for instance|(?<!\bwe )(?<!\byou )(?<!\bwould )like|including|z·? ?b·?|"
    r"zum beispiel|ad es·"
)
_LIST_WORDS = frozenset({"and", "or", "und", "oder", "e", "o", "&", "/", "plus", "etc"})
_REQUIRED_CUE = (
    r"you(?:['’]ll)? (?:have|know|bring|need|should|must|are)\b|candidates? (?:must|should|has|have)\b|"
    r"your (?:experience|knowledge|skills)|du (?:hast|bringst)|sie (?:haben|bringen)"
)
_DUTIES = (
    rf"responsibilit\w*|what you(?:{_APOSTROPHE}ll| will) (?:do|be doing)|duties|your role|the role|"
    r"aufgaben|your impact|deine rolle|about the role|key tasks|"
    r"lo que harás|you will:|position:|what you(?:['’]ll)? be doing"
)
_ABOUT = (
    r"about us|about the company|who we are|our story|company overview|über uns|wer wir sind|qui sommes-nous"
)
_HEADING_CHARS = 70
BULLETS = " \t-•*#·●○▪"
_REQUIRED_HEADING = (
    rf"what we(?:{_APOSTROPHE}re| are) looking for|who we look for|what we look for|what you will need|"
    r"lo que estamos buscando|^[\W_]*skills?\b|you(?:['’]ll)? have\b|you bring|must[- ]have"
)
CLAUSE_END = re.compile(r"[.;\n•]|\s-\s")
CLAUSE_REACH = 250
MENTIONS_PER_SKILL = 20
_LIST_GAP = 70
_ABBREVIATION = re.compile(r"\b(?:e\.g|i\.e|z\.\s?B|ad es|etc)\.", re.IGNORECASE)
CONFIDENCE = {"required": 0.85, "desirable": 0.8, "example": 0.8, "unknown": 0.7}
_ORDER = ("required", "desirable", "example", "unknown")
_TITLE_ROLE_WORDS = r"developers?|dev|engineers?|back ?end|front ?end|full ?stack"


class _Patterns(NamedTuple):
    desirable_after: re.Pattern[str]
    desirable_before: re.Pattern[str]
    example: re.Pattern[str]
    required_cue: re.Pattern[str]
    heading_kinds: tuple[tuple[str, re.Pattern[str]], ...]
    title_role: re.Pattern[str]


@cache
def _patterns() -> _Patterns:
    """Core's words and the installed packs'."""
    found = vocabulary()
    words = found.requirement
    return _Patterns(
        desirable_after=re.compile(rf"^[^\n.;]{{0,25}}?(?:{found.optional_words})(?!\w)", re.IGNORECASE),
        desirable_before=re.compile(
            rf"(?:{found.optional_words})(?:\s+(?:with|in|on))?[\s:]*$", re.IGNORECASE
        ),
        example=re.compile(rf"(?:{_EXAMPLE}|{any_of(words.examples)})\s*:?\s*", re.IGNORECASE),
        required_cue=re.compile(
            rf"(?:{found.required_words})(?! for (?:the|our|an?) (?!role\b|position\b|job\b|post\b)\w)|"
            rf"{_REQUIRED_CUE}|(?<!\w)(?:{any_of(words.candidate_cues)})(?!\w)",
            re.IGNORECASE,
        ),
        heading_kinds=(
            (
                "required",
                re.compile(rf"{found.required_start.pattern}|{_REQUIRED_HEADING}", re.IGNORECASE),
            ),
            ("desirable", found.optional),
            ("duties", re.compile(rf"{_DUTIES}|{any_of(words.duties_headings)}", re.IGNORECASE)),
            ("other", found.required_end),
            ("other", re.compile(rf"{_ABOUT}|{any_of(words.about_headings)}", re.IGNORECASE)),
        ),
        title_role=re.compile(rf"\b(?:{_TITLE_ROLE_WORDS}|{any_of(words.title_roles)})\b"),
    )


@cache
def _families() -> list[RoleFamily]:
    return all_families(installed_packs())


def is_tech_title(title: str) -> bool:
    """Whether a title names a developer role or an IT family, so its stack words are requirements."""
    it_ids = with_subfamilies(["it"], _families())
    return bool(_patterns().title_role.search(normalize(title))) or any(
        f in it_ids for _, f, _ in family_hits(title, _families())
    )


def headings(text: str) -> list[tuple[int, str]]:
    """Where a heading starts a required, desirable or duties part: a short line, or a label before ":"."""
    marks: list[tuple[int, str]] = []
    offset = 0
    for line in text.split("\n"):
        indent = len(line) - len(line.lstrip(BULLETS))
        found: dict[int, str] = {}
        for kind, pattern in _patterns().heading_kinds:
            for match in pattern.finditer(line):
                if (match.start() <= indent and len(line.strip()) <= _HEADING_CHARS) or line[
                    match.end() : match.end() + 1
                ] == ":":
                    found.setdefault(match.start(), kind)
        marks += [(offset + position, kind) for position, kind in found.items()]
        offset += len(line) + 1
    return sorted(marks)


def section_at(
    marks: list[tuple[int, str]], position: int
) -> Requirement | Literal["duties", "other"] | None:
    """The part of the listing a position falls in: the last heading at or before it, None before any."""
    index = bisect_right(marks, (position, "\U0010ffff"))
    return marks[index - 1][1] if index else None  # type: ignore[return-value]


def clause_bounds(text: str, start: int, end: int, ends: re.Pattern[str]) -> tuple[int, int]:
    """Where the clause around a span begins and ends (at `ends`), looking at most CLAUSE_REACH characters
    each way."""
    low = max(0, start - CLAUSE_REACH)
    left = max((m.end() for m in ends.finditer(text, low, start)), default=low)
    right = ends.search(text, end, end + CLAUSE_REACH)
    return left, right.start() if right else min(len(text), end + CLAUSE_REACH)


def _is_example(text: str, left: int, start: int) -> bool:
    """Whether the mention is an item of a list an "e.g." or "such as" introduces, and nothing else."""
    markers = list(_patterns().example.finditer(text, left, start))
    if not markers:
        return False
    between = text[markers[-1].end() : start]
    return len(between) <= _LIST_GAP and all(
        word.lower() in _LIST_WORDS or word.isupper() or word[:1].isupper() or not word.isalpha()
        for word in re.findall(r"[^\s,()]+", between)
    )


def _mention(text: str, masked: str, marks: list[tuple[int, str]], start: int, end: int) -> Requirement:
    left, right = clause_bounds(masked, start, end, CLAUSE_END)
    if _is_example(masked, left, start):
        return "example"
    patterns = _patterns()
    if patterns.desirable_after.search(text[end : end + 40]) or patterns.desirable_before.search(
        text[max(left, start - 25) : start]
    ):
        return "desirable"
    heading = section_at(marks, start)
    if heading in ("required", "desirable"):
        return heading
    return "required" if patterns.required_cue.search(masked, left, right) else "unknown"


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
    text = without_company(f"{title}\n{description}", company)
    boundary = len(title)
    masked = _ABBREVIATION.sub(lambda m: m[0].replace(".", "·"), text)
    marks = headings(text)
    tech_title = is_tech_title(without_company(title, company))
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


def primary_stack(found: list[Skill], title: str, company: str | None) -> list[Skill]:
    """The languages and platforms a tech role requires; any other role has none."""
    if not is_tech_title(without_company(title, company)):
        return []
    return [s for s in found if s.requirement == "required" and taxonomy()[s.id].stack]
