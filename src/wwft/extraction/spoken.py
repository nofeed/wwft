"""Languages the candidate must or may speak: one entry per language, the level only when the ad states it."""

import itertools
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
_REQUIRED = r"need|necessary"
_CEFR = re.compile(rf"(?<!\w)({CEFR})(?!\w)")
_HEADING = r"languages?|sprachen|langues|idiomas"
_BOILERPLATE = re.compile(r"Find more .{0,60} Jobs in .{0,40} on Arbeitnow")
_CONTRAST = r"but|while|whereas|aber"
_BARE = re.compile(r"[\s,&]*(?:(?:and|or|e|und|oder)[\s,]*)*")
# Not "or": "Buona o ottima conoscenza", "native or C1" each state one language's level.
_JOIN = re.compile(r"(?<!\w)(?:and|e|ed|und)(?!\w)", re.IGNORECASE)
_GAP = r"[\s:–-]*"
_OR = re.compile(r"\s*(?:and/|e/)?(?:or|o|oder|/)\s*", re.IGNORECASE)
CONFIDENCE = 0.8


class _Patterns(NamedTuple):
    names: list[str]
    language: re.Pattern[str]
    proficiency: re.Pattern[str]
    required: re.Pattern[str]
    needs: re.Pattern[str]  # what a negator can govern to say a language is not needed
    named_before: re.Pattern[str]
    named_after: re.Pattern[str]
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
    proficiency = rf"{_PROFICIENCY}|{any_of(words.proficiency)}"
    required = rf"{found.required_words}|{_REQUIRED}"
    return _Patterns(
        names=list(names),
        language=re.compile(language, re.IGNORECASE),
        proficiency=re.compile(proficiency, re.IGNORECASE),
        required=re.compile(required, re.IGNORECASE),
        needs=re.compile(rf"{required}|{proficiency}", re.IGNORECASE),
        named_before=re.compile(rf"{language}{_GAP}$", re.IGNORECASE),
        named_after=re.compile(rf"{_GAP}{language}", re.IGNORECASE),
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


def _merged(text: str, bounds: list[tuple[int, int]]) -> list[tuple[int, str]]:
    """The pieces, a bare language merged into the piece after it."""
    merged: list[tuple[int, str]] = []
    pending: int | None = None
    for begin, end in bounds:
        first = begin if pending is None else pending
        pending = first if _bare(text[begin:end]) and end < len(text) else None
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
    return _merged(text, parts)


def _clauses(part: str) -> list[tuple[int, str]]:
    """The part split before each "and", "e"; a piece of language names only joins the next:
    "Livello Italiano: Madrelingua | e Livello Inglese: B1", but "Italian and English at C1"."""
    return _merged(part, list(itertools.pairwise([0, *(m.start() for m in _JOIN.finditer(part)), len(part)])))


def _alternatives(names: list[re.Match[str]], part: str) -> set[int]:
    """Where the languages of an or-list start ("Inglese o tedesco"): none of them alone is required."""
    pairs = itertools.pairwise(names)
    return {m.start() for pair in pairs if _OR.fullmatch(part, pair[0].end(), pair[1].start()) for m in pair}


def _negated(text: str) -> list[bool]:
    """For each requirement or proficiency word, whether a negator governs it: "Italian is not required",
    "senza conoscenza dell'italiano"; not one spent on a level ("not native", "non madrelingua (livello")."""
    levels = vocabulary().levels
    negators = (negator_before(text, m.start()) for m in _patterns().needs.finditer(text))
    return [n is not None and not (levels.search(n["rest"]) or levels.match(text, n.end())) for n in negators]


def _marker(
    part: str, clause: str, alternative: bool, listed: bool
) -> Literal["required", "optional", "unknown"]:
    """Required by a required word, or listed under a requirements heading, but never as one of an or-list;
    a plus in the part, or "not needed" in the language's own clause, is optional."""
    if vocabulary().optional.search(part) or any(_negated(clause)):
        return "optional"
    return "required" if (_patterns().required.search(part) or listed) and not alternative else "unknown"


def _level(text: str) -> str | None:
    """The lowest level the text states, as a code or in words ("buona": B2, native: C2); "non madrelingua"
    states none."""
    words = (m.lastgroup for m in vocabulary().levels.finditer(text) if not negator_before(text, m.start()))
    return min((*(m[1] for m in _CEFR.finditer(text)), *filter(None, words)), default=None)


def _modifies(part: str) -> bool:
    """A level word right beside a language's name: "Inglese: buono", "Ottimo inglese"; not "Ottima azienda
    italiana"."""
    patterns = _patterns()
    return any(
        patterns.named_before.search(part, 0, m.start()) or patterns.named_after.match(part, m.end())
        for m in vocabulary().levels.finditer(part)
    )


def _entries(part: str, quote: str, listed: bool) -> list[SpokenLanguage]:
    """One entry per language the part names, with its own clause's level and marker."""
    patterns = _patterns()
    alternatives = _alternatives(list(patterns.language.finditer(part)), part)
    return [
        SpokenLanguage(
            quote=quote,
            confidence=CONFIDENCE,
            language=next(n for n in patterns.names if m[n]),
            level=_level(clause),
            required=_marker(part, clause, begin + m.start() in alternatives, listed),
        )
        for begin, clause in _clauses(part)
        for m in patterns.language.finditer(clause)
    ]


def spoken_languages(text: str) -> list[SpokenLanguage]:
    marks = headings(text)
    patterns, optional = _patterns(), vocabulary().optional
    found: dict[str, SpokenLanguage] = {}
    previous_valid = False
    for start, part in _parts(_blanked(text)):
        heading = patterns.heading.search(part) is not None
        valid = bool(patterns.language.search(part)) and bool(
            heading
            or patterns.proficiency.search(part)
            or any(_negated(part))
            or _modifies(part)
            or (previous_valid and optional.search(part))
        )
        previous_valid = valid
        if valid:
            listed = heading or section_at(marks, start) == "required"
            for entry in _entries(part, text[start : start + len(part)].strip(), listed):
                found.setdefault(entry.language, entry)
    return list(found.values())
