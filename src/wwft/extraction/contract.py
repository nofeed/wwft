"""What a listing says about the contract: its types, working time, weekly hours and a later conversion."""

import re
from collections.abc import Iterator
from functools import cache
from itertools import chain, islice
from typing import Literal, NamedTuple, get_args

from wwft.extraction.models import Contract, ContractType, Stated, WorkingTime
from wwft.extraction.profile import CONFIDENCE
from wwft.extraction.salary import parse_number
from wwft.extraction.vocabulary import (
    CLAUSE_END,
    any_of,
    clause_bounds,
    negator_before,
    vocabulary,
    words_between,
)

type AgencyTerm = Literal["fixed", "open_ended"]
_CORE: dict[ContractType, str] = {
    "permanent": (
        r"unbefristet\w*|\bpermanent(?:,)? (?:contract|position|role|employment|basis|employee)\b|"
        r"full[ -]time,? permanent|\bCDI\b|durée indéterminée|(?<=Contract: )permanent"
    ),
    "fixed_term": (
        r"fixed[- ]term|(?<![a-z])befristet\w*|\bCDD\b|(?<!\d)\d+[- ]months? contract(?! offer)|"
        r"duration: \d+(?: to \d+)? months?|durée déterminée"
    ),
    "apprenticeship": r"apprenticeship",
    "agency_temp": r"arbeitnehmerüberlassung|zeitarbeit\w*|temporary agency (?:work|contract)",
    "internship": r"\binternship\b|praktikum",
    "freelance_vat": (
        r"freelanc\w*|independent contractor|(?<![\w-])contractor(?![\w-])|self-employed|"
        r"\bb2b (?:contract|contractor|basis|engagement|collaboration|invoice)"
    ),
    "on_call": r"zero[- ]hours? contract|on-call contract|abrufarbeit",
    "seasonal": (
        r"seasonal (?:contract|position|role|job|employment|work)|\bseason \d{4}\b|saison(?:stelle|arbeit)"
    ),
}
# A term the ad states for the job; employee only says it is employment, so it gives way to any of them.
_TERMS: frozenset[ContractType] = frozenset(
    {"permanent", "fixed_term", "apprenticeship", "seasonal", "on_call"}
)
_WORKING: dict[WorkingTime, str] = {
    "full_time": r"full[- ]?time(?! equivalent)|vollzeit|temps plein",
    "part_time": r"part[- ]?time|teilzeit|temps partiel",
}
_HOURS = (
    r"\s?(?:hours?|hrs?|h) ?(?:per|a|/) ?week|\s?(?:stunden|std\.?) ?(?:pro|/|die) ?woche|\s?wochenstunden"
)
# "20 a 30 ore": the second figure of a range is no weekly hours on its own.
_RANGE_BEFORE = re.compile(r"\d\s*(?:[-–/]|to|a|bis)\s*$")
_CONVERSION = (
    r"temp-to-perm|with a view to (?:a )?permanent|possibility of (?:a )?permanent|übernahmemöglichkeit"
)
_ALTERNATIVES = ("or", "oder")
_START, _END = r"(?<![\w-])", r"(?![\w-])"
MAX_WEEKLY_HOURS = 60
RENEWAL_REACH = 6  # permanent wording this many words after a renewal makes it a conversion
MENTIONS_PER_PATTERN = 20  # bounds the pairwise checks on a hostile listing


def _literal(words: list[str]) -> str:
    """The words as a pattern: whole words where they start or end with a letter, either apostrophe."""
    spelled = [
        (_START if word[0].isalnum() else "") + re.escape(word) + (_END if word[-1].isalnum() else "")
        for word in words
    ]
    return "|".join(spelled).replace("'", "['’]") or r"(?!)"


class _Kind(NamedTuple):
    kind: ContractType
    term: AgencyTerm | None
    pattern: re.Pattern[str]


class _Patterns(NamedTuple):
    kinds: list[_Kind]
    alternative_before: re.Pattern[str]
    alternative_after: re.Pattern[str]
    conversion: re.Pattern[str]
    renewal: re.Pattern[str]
    permanent: re.Pattern[str]
    working: dict[WorkingTime, re.Pattern[str]]
    hours: re.Pattern[str]


def _compiled(core: str, words: list[str]) -> re.Pattern[str]:
    return re.compile(f"{core}|{_literal(words)}" if core else _literal(words), re.IGNORECASE)


@cache
def _patterns() -> _Patterns:
    """Core's words and the installed packs'."""
    found = vocabulary()
    words = found.contract
    listed = {
        kind: found.profile.levels.get("intern", []) if kind == "internship" else getattr(words, kind)
        for kind in get_args(ContractType)
    }
    kinds = [
        _Kind(kind, None, _compiled(_CORE.get(kind, ""), listed[kind])) for kind in get_args(ContractType)
    ]
    kinds += [
        _Kind("agency_temp", "fixed", _compiled("", words.agency_fixed)),
        _Kind("agency_temp", "open_ended", _compiled("", words.agency_open_ended)),
    ]
    alternatives = rf"{_literal(list(_ALTERNATIVES))}|{_literal(words.alternatives)}"
    return _Patterns(
        kinds=kinds,
        alternative_before=re.compile(rf"(?:{alternatives})\s+$", re.IGNORECASE),
        alternative_after=re.compile(rf"^\s+(?:{alternatives}|disclosure)", re.IGNORECASE),
        conversion=_compiled(_CONVERSION, words.conversion),
        renewal=_compiled("", found.renewal),
        permanent=next(kind.pattern for kind in kinds if kind.kind == "permanent"),
        working={
            "full_time": _compiled(_WORKING["full_time"], words.full_time),
            "part_time": _compiled(_WORKING["part_time"], words.part_time),
        },
        hours=re.compile(
            rf"(?<![\d.,])(\d{{1,2}}(?:[.,]5)?)(?:{_HOURS}|\s?(?:{any_of(words.weekly_hours)}))",
            re.IGNORECASE,
        ),
    )


class _Found(NamedTuple):
    kind: ContractType
    term: AgencyTerm | None
    start: int
    end: int


def _renewals(text: str) -> Iterator[re.Match[str]]:
    """Each renewal with permanent wording at most RENEWAL_REACH words after it in its clause."""
    patterns = _patterns()
    for match in islice(patterns.renewal.finditer(text), MENTIONS_PER_PATTERN):
        right = clause_bounds(text, match.start(), match.end(), CLAUSE_END)[1]
        permanent = patterns.permanent.search(text, match.end(), right)
        if permanent and words_between(text, match.end(), permanent.start()) <= RENEWAL_REACH:
            yield match


def _without_conversions(text: str) -> str:
    """The text with each conversion clause blanked, a negated renewal's too: "finalizzato all'assunzione a
    tempo indeterminato", "senza rinnovo a tempo indeterminato"."""
    for match in chain(islice(_patterns().conversion.finditer(text), MENTIONS_PER_PATTERN), _renewals(text)):
        right = clause_bounds(text, match.start(), match.end(), CLAUSE_END)[1]
        text = text[: match.start()] + " " * (right - match.start()) + text[right:]
    return text


def _mentions(text: str) -> list[_Found]:
    """Every contract wording outside a conversion clause; where two overlap, the longer one."""
    masked = _without_conversions(text)
    every = [
        _Found(kind.kind, kind.term, m.start(), m.end())
        for kind in _patterns().kinds
        for m in islice(kind.pattern.finditer(masked), MENTIONS_PER_PATTERN)
    ]
    kept: list[_Found] = []
    for found in sorted(every, key=lambda f: (f.start - f.end, f.start)):
        if all(found.end <= other.start or other.end <= found.start for other in kept):
            kept.append(found)
    return sorted(kept, key=lambda f: f.start)


def _alternative(text: str, found: _Found) -> bool:
    patterns = _patterns()
    before = text[max(0, found.start - 10) : found.start]
    return bool(
        patterns.alternative_before.search(before)
        or patterns.alternative_after.match(text[found.end : found.end + 14])
    )


def _clause_partners(text: str, mention: _Found, found: list[_Found]) -> set[int]:
    """The mentions of another type in the mention's clause."""
    left, right = clause_bounds(text, mention.start, mention.end, CLAUSE_END)
    return {
        j
        for j, other in enumerate(found)
        if other.kind != mention.kind and left < other.end and other.start < right
    }


def _alternatives(text: str, found: list[_Found]) -> tuple[set[ContractType], set[int]]:
    """(types offered as "or" beside no other type, mentions offered as "or" beside another type).

    "Teilzeit oder Freelance" offers freelance against something that is no contract type, so it states none.
    """
    dropped: set[ContractType] = set()
    offered: set[int] = set()
    for i, mention in enumerate(found):
        if not _alternative(text, mention):
            continue
        partners = _clause_partners(text, mention, found)
        if partners:
            offered |= {i, *partners}
        else:
            dropped.add(mention.kind)
    return dropped, offered


def contract_type(text: str) -> list[Contract]:
    """Each type the ad offers, two joined by "or" included.

    `employee` stands only where no term is stated, or beside agency work as its direct alternative.
    """
    found = _mentions(text)
    dropped, offered = _alternatives(text, found)
    # "Partita IVA per una collaborazione a tempo determinato": the term is the freelance engagement's.
    freelance_terms = {
        i
        for i, mention in enumerate(found)
        if mention.kind == "fixed_term"
        and i not in offered
        and any(found[j].kind == "freelance_vat" for j in _clause_partners(text, mention, found))
    }
    kept = [
        (i, mention)
        for i, mention in enumerate(found)
        if mention.kind not in dropped and i not in freelance_terms
    ]
    kinds = {mention.kind for _, mention in kept}
    direct = any(i in offered for i, mention in kept if mention.kind == "employee")
    if kinds & _TERMS or ("agency_temp" in kinds and not direct):
        kept = [(i, mention) for i, mention in kept if mention.kind != "employee"]
    first: dict[ContractType, _Found] = {}
    for _, mention in kept:
        first.setdefault(mention.kind, mention)
    term = next((m.term for _, m in kept if m.term), None)
    return [
        Contract(
            value=kind,
            quote=text[mention.start : mention.end],
            confidence=CONFIDENCE,
            agency_term=term if kind == "agency_temp" else None,
        )
        for kind, mention in first.items()
    ]


def working_time(text: str) -> Stated[WorkingTime] | None:
    """Full or part time, when the ad names one of them only and does not negate it."""
    found = {
        kind: m
        for kind, pattern in _patterns().working.items()
        if (m := next((m for m in pattern.finditer(text) if not negator_before(text, m.start())), None))
    }
    if len(found) != 1:
        return None
    ((kind, match),) = found.items()
    return Stated(value=kind, quote=match[0], confidence=CONFIDENCE)


def hours_per_week(text: str) -> Stated[float] | None:
    """The weekly hours the ad states, when it states one figure; a range or two figures state none."""
    found = [
        m
        for m in islice(_patterns().hours.finditer(text), MENTIONS_PER_PATTERN)
        if not _RANGE_BEFORE.search(text[max(0, m.start() - 6) : m.start()])
    ]
    hours = {parse_number(m[1]) for m in found}
    if len(hours) != 1 or not 0 < (value := hours.pop()) <= MAX_WEEKLY_HOURS:
        return None
    return Stated(value=value, quote=found[0][0], confidence=CONFIDENCE)


def conversion_prospect(text: str) -> Stated[bool] | None:
    """A stated path to a longer or direct contract: "finalità assuntiva", "possibilità di trasformazione"."""
    renewals = (m for m in _renewals(text) if not negator_before(text, m.start()))
    match = _patterns().conversion.search(text) or next(renewals, None)
    return Stated(value=True, quote=match[0], confidence=CONFIDENCE) if match else None
