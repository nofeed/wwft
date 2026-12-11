"""The company named in the listing, and the agency when an agency posted it."""

import re
from functools import cache

from wwft.companies import legal_forms, normalize_company
from wwft.extraction.models import Stated
from wwft.extraction.vocabulary import any_of
from wwft.packs import installed_packs

_BRANCH_WORDS = frozenset({"filiale", "branch", "divisione", "division", "sede", "office"})
_COMPANY_LINE = re.compile(r"^Company:[ \t]*(.+?)[ \t]*$", re.MULTILINE)
_AGENCY_NAME = re.compile(
    r"personalvermittlung|personalberatung|recruit(?:ment|ing)|staffing|headhunt|executive search|"
    r"agenzia per il lavoro",
    re.IGNORECASE,
)
_CLIENT_PHRASES = re.compile(
    r"\bour client (?:is|has|are) (?:a|an|one)\b|"
    r"\b(?:recruit\w*|hir(?:e|ing)|search(?:ing)? for|looking for)\b[^.\n]{0,40}?"
    r"\b(?:on behalf of|for) (?:our|one of our|a|an|the) (?:client|customer)s?\b|"
    r"unser(?:en|em|e)? (?:kunden|mandanten|klienten) (?:suchen|ist)|"
    r"im auftrag (?:von|eines|einer)|\bil nostro cliente (?:è|cerca|ricerca)\b|"
    r"\bnotre client (?:est|recherche|cherche)\b|"
    r"\bper conto di (?:un|una|uno)\s(?:\w+\s){0,3}?(?:cliente|azienda|gruppo|società)\b|"
    r"\bper (?:un (?:nostro )?)?cliente\b[^.\n]{0,60}\b(?:ricerchiamo|cerchiamo|selezioniamo)\b",
    re.IGNORECASE,
)
_GENERIC_NAME_WORDS = frozenset(
    {"italia", "italy", "group", "gruppo", "holding", "international", "spa", "srl"}
)
_NAMED_CLIENT = re.compile(
    r"(?i:per conto di|on behalf of)[ \t]+((?:[A-Z][\w.&-]*)(?:[ \t]+(?:[A-Z][\w.&-]*|S\.r\.l\.|S\.p\.A\.))*)"
)
_CLIENT_WORDS = re.compile(r"\b(?:our|the|il|nostro|client[ei]?|customer)\b", re.IGNORECASE)
CONFIDENCE = 0.85


@cache
def _pack_words() -> tuple[re.Pattern[str], list[list[str]], frozenset[str]]:
    """(phrases an agency's post uses, agency names as words, legal forms) from the installed packs."""
    packs = installed_packs()
    forms = legal_forms(packs)
    phrases = [w for pack in packs for w in pack.agency_phrases]
    pattern = rf"(?<!\w)(?:{any_of(phrases)})(?!\w)"
    names = [normalize_company(n, forms).split() for pack in packs for n in pack.agency_names]
    return re.compile(pattern, re.IGNORECASE), names, forms


def _is_agency_name(company: str) -> bool:
    """Whether a company is a listed agency: its name, then only words like "Italia" or "Group"."""
    _, names, forms = _pack_words()
    words = normalize_company(company, forms).split()
    for name in names:
        rest = words[len(name) :]
        if words[: len(name)] == name and (set(rest) <= _GENERIC_NAME_WORDS or rest[0] in _BRANCH_WORDS):
            return True
    return False


def is_agency_post(text: str, company: str | None) -> bool:
    phrases, _, _ = _pack_words()
    return bool(
        _CLIENT_PHRASES.search(text)
        or phrases.search(text)
        or (company and (_AGENCY_NAME.search(company) or _is_agency_name(company)))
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
    named = client[1] if client and not _CLIENT_WORDS.search(client[1]) else None
    employer = Stated(value=named, quote=named, confidence=0.7) if named else None
    return employer, agency
