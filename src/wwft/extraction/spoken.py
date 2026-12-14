"""Languages the candidate must or may speak: one entry per language, the level only when the ad states it."""

import re
from functools import cache
from typing import Literal, NamedTuple

from wwft.extraction.models import SpokenLanguage
from wwft.extraction.requirements import headings, section_at
from wwft.extraction.vocabulary import CEFR, any_of, named_groups, negator_before, vocabulary

_PROFICIENCY = (
    r"fluen|proficien|command|knowledge|skills?|speaker|speaking|spoken|written|kenntnisse|sprech|"
    r"native|mother tongue|muttersprach|\b[ABC][12]\b|level|niveau|competen|languages?\b|"
    r"advanced|intermediate|conversational|business|professional|pratique|maîtrise|connaissance|sprachen"
)
_REQUIRED = r"need|necessary|fluen|proficien|excellent|very good|sehr gut|native"
_CEFR = re.compile(rf"(?<!\w)({CEFR})(?!\w)")
_HEADING = r"languages?|sprachen|langues|idiomas"
_BOILERPLATE = re.compile(r"Find more .{0,60} Jobs in .{0,40} on Arbeitnow")
_CONTRAST = r"but|while|whereas|aber"
_BARE = re.compile(r"[\s,&]*(?:(?:and|or|e|und|oder)[\s,]*)*")
CONFIDENCE = 0.8


class _Patterns(NamedTuple):
    names: list[str]
    language: re.Pattern[str]
    proficiency: re.Pattern[str]
    required: re.Pattern[str]
    heading: re.Pattern[str]
    market: re.Pattern[str]
    contrast: re.Pattern[str]


@cache
def _patterns() -> _Patterns:
    """Core's words and the installed packs'."""
    found = vocabulary()
    words = found.language
    names = {name: any_of(spelled) for name, spelled in found.languages.values()}
    language = r"(?<![\w-])(" + named_groups(names) + r")(?:kenntnisse\w*|sprachig\w*)?(?![\w-])"
    return _Patterns(
        names=list(names),
        language=re.compile(language, re.IGNORECASE),
        proficiency=re.compile(rf"{_PROFICIENCY}|{any_of(words.proficiency)}", re.IGNORECASE),
        required=re.compile(rf"{found.required_words}|{_REQUIRED}|{any_of(words.required)}", re.IGNORECASE),
        heading=re.compile(rf"(?:^|\s)(?:{_HEADING}|{any_of(words.headings)})\s*:", re.IGNORECASE),
        market=re.compile(
            rf"{language}[- ]speaking (?:market|countr|region|customer|client|audience|world|area)\w*",
            re.IGNORECASE,
        ),
        contrast=re.compile(rf"(?<!\s)\s+(?:{_CONTRAST}|{any_of(words.contrast)})\s+", re.IGNORECASE),
    )


def _blanked(text: str) -> str:
    return _patterns().market.sub(
        lambda m: " " * len(m[0]), _BOILERPLATE.sub(lambda m: " " * len(m[0]), text)
    )


def _bare(part: str) -> bool:
    """A part holding nothing but language names ("Italian"): it belongs to what follows."""
    language = _patterns().language
    return bool(language.search(part)) and _BARE.fullmatch(language.sub("", part)) is not None


def _parts(text: str) -> list[tuple[int, str]]:
    """Clauses, split at sentence ends and at commas outside brackets; a bare language joins the next part."""
    parts: list[tuple[int, int]] = []
    contrasts = {m.start(): m.end() for m in _patterns().contrast.finditer(text)}
    start, depth = 0, 0
    for i, char in enumerate(text):
        depth += (char == "(") - (char == ")" and depth > 0)
        if char in "\n.;•·" or (char == "," and depth == 0 and text[i + 1 : i + 2] == " "):
            parts.append((start, i))
            start = i + 1
        elif i in contrasts:
            parts.append((start, i))
            start = contrasts[i]
    parts.append((start, len(text)))
    merged: list[tuple[int, str]] = []
    pending: int | None = None
    for begin, end in parts:
        first = begin if pending is None else pending
        pending = first if _bare(text[begin:end]) and end < len(text) else None
        if pending is None:
            merged.append((first, text[first:end]))
    return merged


def _not_needed(part: str) -> bool:
    """The part says its language is not needed ("Italian is not required", "non è richiesto l'italiano")."""
    return any(negator_before(part, m.start()) for m in _patterns().required.finditer(part))


def _marker(part: str, section: str | None, heading: bool) -> Literal["required", "optional", "unknown"]:
    if vocabulary().optional.search(part) or _not_needed(part):
        return "optional"
    if _patterns().required.search(part) or heading or section == "required":
        return "required"
    return "unknown"


def _level(part: str) -> str | None:
    """The lowest level the part states, as a code or in words ("buona": B2, native: C2)."""
    words = (m.lastgroup for m in vocabulary().levels.finditer(part))
    return min((*(m[1] for m in _CEFR.finditer(part)), *filter(None, words)), default=None)


def spoken_languages(text: str) -> list[SpokenLanguage]:
    marks = headings(text)
    patterns, optional = _patterns(), vocabulary().optional
    found: dict[str, SpokenLanguage] = {}
    previous_valid = False
    for start, part in _parts(_blanked(text)):
        names = [next(n for n in patterns.names if m[n]) for m in patterns.language.finditer(part)]
        heading = patterns.heading.search(part) is not None
        valid = bool(names) and bool(
            heading
            or patterns.proficiency.search(part)
            or _not_needed(part)
            or (previous_valid and optional.search(part))
        )
        previous_valid = valid
        if not valid:
            continue
        marker = _marker(part, section_at(marks, start), heading)
        for name in names:
            found.setdefault(
                name,
                SpokenLanguage(
                    quote=text[start : start + len(part)].strip(),
                    confidence=CONFIDENCE,
                    language=name,
                    level=_level(part),
                    required=marker,
                ),
            )
    return list(found.values())
