"""The company named in the listing, and the agency when an agency posted it."""

import re
from collections.abc import Iterator
from functools import cache
from typing import NamedTuple

from wwft.claims import normalize
from wwft.companies import legal_forms, normalize_company
from wwft.extraction.agency import agency_signals
from wwft.extraction.language import FUNCTION_WORDS
from wwft.extraction.models import Stated
from wwft.extraction.vocabulary import SENTENCE_END, any_of, clause_bounds, vocabulary, whole
from wwft.packs import installed_packs

_BRANCH_WORDS = ("branch", "division", "office")
_COMPANY_LINE = re.compile(r"^Company:[ \t]*(.+?)[ \t]*$", re.MULTILINE)
_AGENCY_NAME = r"personalvermittlung|personalberatung|recruit(?:ment|ing)|staffing|headhunt|executive search"
_CLIENT_PHRASES = re.compile(
    r"\bour client(?: (?:is|has|are) (?:a|an|one)\b|,)|"
    r"unser(?:en|em|e)? (?:kunden|mandanten|klienten) (?:suchen|ist)|"
    r"im auftrag (?:von|eines|einer)|"
    r"\bnotre client (?:est|recherche|cherche)\b|"
    r"\bper conto di (?:un|una|uno)\s(?:\w+\s){0,3}?(?:cliente|azienda|gruppo|società)\b|"
    r"\bper (?:un (?:nostro )?)?cliente\b[^.\n]{0,60}\b(?:ricerchiamo|cerchiamo|selezioniamo)\b",
    re.IGNORECASE,
)
# Clients a consultancy also works for: an agency's only when the sentence recruits.
_CLIENT_MENTIONS = re.compile(
    r"\bon behalf of (?:(?:our|one of our|a|an|the) )?(?:client|customer)s?\b|"
    r"\bfor one of our clients\b|\bfor our client\b(?![’'])",
    re.IGNORECASE,
)
_RECRUITING = r"recruit(?:s|ing)?|hir(?:e|es|ing)|seek(?:s|ing)?|looking for"
_CLIENT_WORDS = (
    "the", "a", "an", "one", "of", "our", "client", "clients", "customer", "customers", "leading",
)  # fmt: skip
_ON_BEHALF = r"(?i:per conto di|on behalf of)"
_GENERIC_NAME_WORDS = ("group", "holding", "international")
# Capitalised words joined by spaces, "&" or "–" ("Il Sole 24 Ore"); a full stop ends it, not in "S.r.l.".
_NAME_WORD = r"[A-Z0-9][\w&'’-]*(?:(?:\.\w+)+\.?)?"
_NAMED_CLIENT = re.compile(
    rf"{_ON_BEHALF}[ \t]+((?=[A-Z]){_NAME_WORD}(?:[ \t]+(?:{_NAME_WORD}|[&–](?=[ \t])))*)"
)
_ON_BEHALF_CUE = re.compile(rf"\b{_ON_BEHALF}")
_DESCRIBED = 4  # shortest word of a client description that counts
_FEWEST_DESCRIBED = 3  # words a description needs to be compared at all
SAME_CLIENT = 0.6  # share of description words two posts must have in common to be the same client
CONFIDENCE = 0.85


class _PackWords(NamedTuple):
    phrases: re.Pattern[str]
    own_hiring: re.Pattern[str]
    agency_name: re.Pattern[str]
    # Agency names as words, and the words that may follow one: a branch, or a name naming no other company.
    names: list[list[str]]
    branch: frozenset[str]
    generic: frozenset[str]
    forms: frozenset[str]
    client_words: frozenset[str]
    recruiting: re.Pattern[str]


@cache
def _pack_words() -> _PackWords:
    """Core's words and the installed packs'."""
    packs = installed_packs()
    forms = legal_forms(packs)
    phrases = [w for pack in packs for w in pack.agency_phrases]
    branch = [w for pack in packs for w in pack.branch_words]
    generic = [w for pack in packs for w in pack.generic_name_words + pack.country_names]
    words = vocabulary().agency
    return _PackWords(
        phrases=re.compile(whole(any_of(phrases)), re.IGNORECASE),
        own_hiring=re.compile(
            whole(any_of(w for pack in packs for w in pack.own_hiring_phrases)), re.IGNORECASE
        ),
        agency_name=re.compile(
            rf"{_AGENCY_NAME}|{any_of(w for pack in packs for w in pack.agency_name_words)}", re.IGNORECASE
        ),
        names=[normalize_company(n, forms).split() for pack in packs for n in pack.agency_names],
        branch=frozenset(normalize(w) for w in (*_BRANCH_WORDS, *branch)),
        generic=frozenset(normalize(w) for w in (*_GENERIC_NAME_WORDS, *generic)),
        forms=forms,
        client_words=frozenset(normalize(w) for w in (*_CLIENT_WORDS, *words.client_words)),
        recruiting=re.compile(whole(f"{_RECRUITING}|{any_of(words.recruiting)}"), re.IGNORECASE),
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


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", normalize(text))


def _named_clients(text: str) -> Iterator[re.Match[str]]:
    """Each "per conto di Acme": a name made only of words like "Azienda Cliente" names no client."""
    known = _pack_words().client_words
    return (match for match in _NAMED_CLIENT.finditer(text) if not set(_words(match[1])) <= known)


def _recruits_for_a_client(text: str) -> bool:
    """A client a consultancy might also serve, in a sentence that recruits."""
    recruiting = _pack_words().recruiting
    return any(
        recruiting.search(text, *clause_bounds(text, m.start(), m.end(), SENTENCE_END))
        for m in _CLIENT_MENTIONS.finditer(text)
    )


def is_agency_post(text: str, company: str | None) -> bool:
    known = _pack_words()
    return bool(
        _CLIENT_PHRASES.search(text)
        or known.phrases.search(text)
        or _recruits_for_a_client(text)
        or any(signal.value == "authorisation_line" for signal in agency_signals(text))
        or (company and (known.agency_name.search(company) or _is_agency_name(company)))
    )


def _client_cues(text: str) -> list[re.Match[str]]:
    """The first mention of a client by each client cue: "per conto di", "azienda cliente"."""
    patterns = (_CLIENT_PHRASES, _pack_words().phrases, _CLIENT_MENTIONS, _ON_BEHALF_CUE)
    return [found for pattern in patterns if (found := pattern.search(text))]


def client_description(title: str, description: str, company: str) -> frozenset[str]:
    """The words describing an agency's unnamed client, from the first client cue to its sentence's end,
    minus client words ("importante azienda cliente"), recruiting verbs, function words, agency and title."""
    known = _pack_words()
    cues = _client_cues(description)
    if not cues:
        return frozenset()
    cue = min(cues, key=lambda found: found.start())
    dropped = known.client_words.union(*FUNCTION_WORDS.values(), _words(f"{company} {title}"))
    end = clause_bounds(description, cue.start(), cue.end(), SENTENCE_END)[1]
    words = _words(known.recruiting.sub(" ", description[cue.end() : end]))
    return frozenset(w for w in words if len(w) >= _DESCRIBED and w not in dropped)


def same_client(first: frozenset[str], second: frozenset[str]) -> bool:
    enough = min(len(first), len(second)) >= _FEWEST_DESCRIBED
    return enough and len(first & second) / len(first | second) >= SAME_CLIENT


def company_of(text: str, company: str | None) -> str | None:
    if company:
        return company
    match = _COMPANY_LINE.search(text)
    return match[1] if match else None


def employer_and_agency(text: str, company: str | None) -> tuple[Stated[str] | None, Stated[str] | None]:
    """(employer, agency): an agency's post names the agency, and the employer only if the text does. An
    agency hiring for itself, with no client cue, is the employer."""
    name = company_of(text, company)
    if not name:
        return None, None
    hires_itself = _pack_words().own_hiring.search(text) and not _client_cues(text)
    if not is_agency_post(text, name) or hires_itself:
        return Stated(value=name, quote=name, confidence=CONFIDENCE), None
    agency = Stated(value=name, quote=name, confidence=CONFIDENCE)
    client = next(_named_clients(text), None)
    if client is None:
        return None, agency
    return Stated(value=client[1], quote=client[1], confidence=0.7), agency
