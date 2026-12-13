"""The company named in the listing, and the agency when an agency posted it."""

import re
from functools import cache
from typing import NamedTuple

from wwft.claims import normalize
from wwft.companies import legal_forms, normalize_company
from wwft.extraction.agency import agency_signals
from wwft.extraction.models import Stated
from wwft.extraction.vocabulary import any_of
from wwft.packs import installed_packs

_BRANCH_WORDS = ("branch", "division", "office")
_COMPANY_LINE = re.compile(r"^Company:[ \t]*(.+?)[ \t]*$", re.MULTILINE)
_AGENCY_NAME = r"personalvermittlung|personalberatung|recruit(?:ment|ing)|staffing|headhunt|executive search"
_CLIENT_PHRASES = re.compile(
    r"\bour client (?:is|has|are) (?:a|an|one)\b|"
    r"\bon behalf of (?:our|one of our|a|an|the) (?:client|customer)s?\b|"
    r"unser(?:en|em|e)? (?:kunden|mandanten|klienten) (?:suchen|ist)|"
    r"im auftrag (?:von|eines|einer)|"
    r"\bnotre client (?:est|recherche|cherche)\b|"
    r"\bper conto di (?:un|una|uno)\s(?:\w+\s){0,3}?(?:cliente|azienda|gruppo|società)\b|"
    r"\bper (?:un (?:nostro )?)?cliente\b[^.\n]{0,60}\b(?:ricerchiamo|cerchiamo|selezioniamo)\b|"
    r"\bfor one of our clients\b",
    re.IGNORECASE,
)
_GENERIC_NAME_WORDS = ("group", "holding", "international")
_NAMED_CLIENT = re.compile(r"(?i:per conto di|on behalf of)[ \t]+((?:[A-Z][\w.&-]*)(?:[ \t]+[A-Z][\w.&-]*)*)")
CONFIDENCE = 0.85


class _PackWords(NamedTuple):
    phrases: re.Pattern[str]
    agency_name: re.Pattern[str]
    # Agency names as words, and the words that may follow one: a branch, or a name naming no other company.
    names: list[list[str]]
    branch: frozenset[str]
    generic: frozenset[str]
    forms: frozenset[str]


@cache
def _pack_words() -> _PackWords:
    """Core's words and the installed packs'."""
    packs = installed_packs()
    forms = legal_forms(packs)
    phrases = [w for pack in packs for w in pack.agency_phrases]
    branch = [w for pack in packs for w in pack.branch_words]
    generic = [w for pack in packs for w in pack.generic_name_words + pack.country_names]
    return _PackWords(
        phrases=re.compile(rf"(?<!\w)(?:{any_of(phrases)})(?!\w)", re.IGNORECASE),
        agency_name=re.compile(
            rf"{_AGENCY_NAME}|{any_of(w for pack in packs for w in pack.agency_name_words)}", re.IGNORECASE
        ),
        names=[normalize_company(n, forms).split() for pack in packs for n in pack.agency_names],
        branch=frozenset(normalize(w) for w in (*_BRANCH_WORDS, *branch)),
        generic=frozenset(normalize(w) for w in (*_GENERIC_NAME_WORDS, *generic)),
        forms=forms,
    )


def _is_agency_name(company: str) -> bool:
    """Whether a company is a listed agency: its name, then only words like "Italia" or "Group"."""
    known = _pack_words()
    words = normalize_company(company, known.forms).split()
    for name in known.names:
        rest = words[len(name) :]
        if words[: len(name)] == name and (set(rest) <= known.generic or rest[0] in known.branch):
            return True
    return False


def is_agency_post(text: str, company: str | None) -> bool:
    known = _pack_words()
    return bool(
        _CLIENT_PHRASES.search(text)
        or known.phrases.search(text)
        or any(signal.value == "authorisation_line" for signal in agency_signals(text))
        or (company and (known.agency_name.search(company) or _is_agency_name(company)))
    )


def company_of(text: str, company: str | None) -> str | None:
    if company:
        return company
    match = _COMPANY_LINE.search(text)
    return match[1] if match else None


def employer_and_agency(text: str, company: str | None) -> tuple[Stated[str] | None, Stated[str] | None]:
    """(employer, agency): an agency's post names the agency, and the employer only if the text does."""
    name = company_of(text, company)
    if not name:
        return None, None
    if not is_agency_post(text, name):
        return Stated(value=name, quote=name, confidence=CONFIDENCE), None
    agency = Stated(value=name, quote=name, confidence=CONFIDENCE)
    client = _NAMED_CLIENT.search(text)
    employer = Stated(value=client[1], quote=client[1], confidence=0.7) if client else None
    return employer, agency
