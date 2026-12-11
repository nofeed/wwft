"""Languages the candidate must or may speak: one entry per language, the level only when the ad states it."""

import re
from typing import Literal

from wwft.extraction.models import SpokenLanguage
from wwft.extraction.vocabulary import (
    LANGUAGES,
    OPTIONAL_WORDS,
    REQUIRED_END,
    REQUIRED_START,
    REQUIRED_WORDS,
)

_NAMES = {name: "|".join(words) for name, words in LANGUAGES.values()}
_LANGUAGE = re.compile(
    r"(?<![\w-])("
    + "|".join(f"(?P<{name}>{words})" for name, words in _NAMES.items())
    + r")(?:kenntnisse\w*|sprachig\w*)?(?![\w-])",
    re.IGNORECASE,
)
_PROFICIENCY = re.compile(
    r"fluen|proficien|command|knowledge|skills?|speaker|speaking|spoken|written|kenntnisse|sprech|conoscenza|"
    r"madrelingua|native|mother tongue|muttersprach|\b[ABC][12]\b|level|livello|niveau|competen|languages?\b|"
    r"advanced|intermediate|conversational|business|professional|pratique|maîtrise|connaissance|"
    r"sprachen|lingue",
    re.IGNORECASE,
)
_OPTIONAL = re.compile(OPTIONAL_WORDS, re.IGNORECASE)
_REQUIRED = re.compile(
    rf"{REQUIRED_WORDS}|need|fluen|proficien|excellent|very good|sehr gut|ottima|ottimo|madrelingua|native",
    re.IGNORECASE,
)
_NATIVE = re.compile(
    r"native|madrelingua|mother tongue|muttersprach|langue maternelle|lengua materna|nativo", re.I
)
_CEFR = re.compile(r"(?<![\w])([ABC][12])(?![\w])")
_HEADING = re.compile(r"(?:^|\s)(?:languages?|lingue|sprachen|langues|idiomas)\s*:", re.IGNORECASE)
_BOILERPLATE = re.compile(r"Find more .{0,60} Jobs in .{0,40} on Arbeitnow")
_MARKET = re.compile(
    rf"{_LANGUAGE.pattern}[- ]speaking (?:market|countr|region|customer|client|audience|world|area)\w*",
    re.IGNORECASE,
)
_CONTRAST = re.compile(r"(?<!\s)\s+(?:but|while|whereas|aber|ma|mentre)\s+", re.IGNORECASE)
_BARE = re.compile(r"[\s,&]*(?:(?:and|or|e|und|oder)[\s,]*)*")
CONFIDENCE = 0.8


def _blanked(text: str) -> str:
    return _MARKET.sub(lambda m: " " * len(m[0]), _BOILERPLATE.sub(lambda m: " " * len(m[0]), text))


def _bare(part: str) -> bool:
    """A part holding nothing but language names ("Italian"): it belongs to what follows."""
    return bool(_LANGUAGE.search(part)) and _BARE.fullmatch(_LANGUAGE.sub("", part)) is not None


def _parts(text: str) -> list[tuple[int, str]]:
    """Clauses, split at sentence ends and at commas outside brackets; a bare language joins the next part."""
    parts: list[tuple[int, int]] = []
    contrasts = {m.start(): m.end() for m in _CONTRAST.finditer(text)}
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


def _sections(text: str) -> list[tuple[int, str]]:
    marks = [(m.start(), "required") for m in REQUIRED_START.finditer(text)]
    marks += [(m.start(), "other") for m in REQUIRED_END.finditer(text)]
    return sorted(marks)


def _section_at(marks: list[tuple[int, str]], position: int) -> str:
    return next((kind for start, kind in reversed(marks) if start <= position), "other")


def _marker(part: str, section: str, heading: bool) -> Literal["required", "optional", "unknown"]:
    if _OPTIONAL.search(part):
        return "optional"
    if _REQUIRED.search(part) or heading or section == "required":
        return "required"
    return "unknown"


def _level(part: str) -> str | None:
    if _NATIVE.search(part):
        return "C2"
    cefr = _CEFR.search(part)
    return cefr[1] if cefr else None


def spoken_languages(text: str) -> list[SpokenLanguage]:
    marks = _sections(text)
    found: dict[str, SpokenLanguage] = {}
    previous_valid = False
    for start, part in _parts(_blanked(text)):
        names = [next(n for n in _NAMES if m[n]) for m in _LANGUAGE.finditer(part)]
        heading = _HEADING.search(part) is not None
        valid = bool(names) and bool(
            heading or _PROFICIENCY.search(part) or (previous_valid and _OPTIONAL.search(part))
        )
        previous_valid = valid
        if not valid:
            continue
        marker = _marker(part, _section_at(marks, start), heading)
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
