"""Languages the candidate must or may speak: one entry per language, the level only when the ad states it."""

import itertools
import re
from collections.abc import Callable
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
_JOINS = r"and|or|e|ed|o|und|oder"
_BARE = re.compile(rf"[\s,&]*(?:(?:{_JOINS})[\s,]*)*", re.IGNORECASE)
_JOIN = re.compile(rf"(?<!\w)(?:{_JOINS})(?!\w)", re.IGNORECASE)
NEAR_WORDS = 3  # a level word makes a clause about a language only this many words or fewer from its name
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


def _merged(
    text: str, bounds: list[tuple[int, int]], joins_next: Callable[[str], bool]
) -> list[tuple[int, str]]:
    """The pieces, each one `joins_next` holds for merged into the piece after it."""
    merged: list[tuple[int, str]] = []
    pending: int | None = None
    for begin, end in bounds:
        first = begin if pending is None else pending
        pending = first if joins_next(text[begin:end]) and end < len(text) else None
        if pending is None:
            merged.append((first, text[first:end]))
    return merged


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
    return _merged(text, parts, _bare)


def _clauses(part: str) -> list[str]:
    """The part split before each "and", "e", "or"; a piece naming no language, or only languages, joins
    the next: "Livello Italiano: Madrelingua | e Livello Inglese: B1", but "Italian and English at C1"."""
    cuts = list(itertools.pairwise([0, *(m.start() for m in _JOIN.finditer(part)), len(part)]))
    language = _patterns().language
    return [
        clause for _, clause in _merged(part, cuts, lambda piece: _bare(piece) or not language.search(piece))
    ]


def _negated(text: str) -> list[bool]:
    """For each requirement word, whether a negator governs it ("Italian is not required")."""
    return [bool(negator_before(text, m.start())) for m in _patterns().required.finditer(text)]


def _marker(
    part: str, clause: str, section: str | None, heading: bool
) -> Literal["required", "optional", "unknown"]:
    """A plus in the part, or "not needed" in the language's own clause, is optional."""
    if vocabulary().optional.search(part) or any(_negated(clause)):
        return "optional"
    if _patterns().required.search(part) or heading or section == "required":
        return "required"
    return "unknown"


def _level(text: str) -> str | None:
    """The lowest level the text states, as a code or in words ("buona": B2, native: C2); "non madrelingua"
    states none."""
    words = (m.lastgroup for m in vocabulary().levels.finditer(text) if not negator_before(text, m.start()))
    return min((*(m[1] for m in _CEFR.finditer(text)), *filter(None, words)), default=None)


def _near_level(part: str, names: list[re.Match[str]]) -> bool:
    """A level word close to a language's name ("Inglese: buono", "Buone conoscenze della lingua inglese")."""
    for level in vocabulary().levels.finditer(part):
        for name in names:
            first, second = sorted((level, name), key=lambda m: m.start())
            if len(part[first.end() : second.start()].split()) <= NEAR_WORDS:
                return True
    return False


def _entries(part: str, quote: str, section: str | None, heading: bool) -> list[SpokenLanguage]:
    """One entry per language the part names, with its own clause's level and marker."""
    patterns = _patterns()
    entries = []
    for clause in _clauses(part):
        for m in patterns.language.finditer(clause):
            entries.append(
                SpokenLanguage(
                    quote=quote,
                    confidence=CONFIDENCE,
                    language=next(n for n in patterns.names if m[n]),
                    level=_level(clause),
                    required=_marker(part, clause, section, heading),
                )
            )
    return entries


def spoken_languages(text: str) -> list[SpokenLanguage]:
    marks = headings(text)
    patterns, optional = _patterns(), vocabulary().optional
    found: dict[str, SpokenLanguage] = {}
    previous_valid = False
    for start, part in _parts(_blanked(text)):
        names = list(patterns.language.finditer(part))
        heading = patterns.heading.search(part) is not None
        valid = bool(names) and bool(
            heading
            or patterns.proficiency.search(part)
            or any(_negated(part))
            or _near_level(part, names)
            or (previous_valid and optional.search(part))
        )
        previous_valid = valid
        if not valid:
            continue
        quote = text[start : start + len(part)].strip()
        for entry in _entries(part, quote, section_at(marks, start), heading):
            found.setdefault(entry.language, entry)
    return list(found.values())
