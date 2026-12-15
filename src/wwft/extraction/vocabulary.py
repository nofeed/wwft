"""The words that make something optional or required, and the language names, shared by the extractors.

Each installed market pack adds its language's words. Core keeps English, German, French and Spanish, and
Italian only where it is not a word list: regex structure (agency client phrases; "ha N anni"), the "ad es"
abbreviation core masks, spellings another core language shares (italiano, nativo, e, o, a, un, solo, non,
freelance) and the ad-language stopwords.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from functools import cache
from typing import NamedTuple

from wwft.extraction.models import Stated
from wwft.languages import LANGUAGES
from wwft.packs import (
    AgencyWords,
    ContractWords,
    LanguageWords,
    PracticalWords,
    ProfileWords,
    RequirementWords,
    ReservedWords,
    ResumeWords,
    installed_packs,
    union_words,
)

_OPTIONAL_WORDS = (
    r"nice[- ]to[- ]haves?|a plus|is a plus|are a plus|\bplus\b|a bonus|bonus|an advantage|preferred|"
    r"preferably|ideally|desirable|optional|would be great|deseable|von vorteil|w[üu]nschenswert"
)
_REQUIRED_WORDS = r"required|must|essential|mandatory|erforderlich|zwingend|voraussetzung"
_NEGATION = r"\bnot\b|n['’]t|\bno\b|\bnever|\bnicht|\bkein\w*|\bnon\b(?!-)"
NEGATION_REACH = 40
# Native-speaker wording, which counts as C2, and a CEFR level.
_NATIVE = r"native(?: speaker)?|mother tongue|muttersprach\w*|langue maternelle|lengua materna|nativo"
CEFR = r"[ABC][12]"
# Skills whose bare name is also a common word: a mention counts only beside tech wording or other skills.
PROSE_SKILLS = frozenset({"spark"})
TECH_BEFORE = r"apache\s+$"
TECH_AFTER = r"^\s+(?:sql|streaming|mllib|jobs?|clusters?|applications?|dataframes?)\b"
_REQUIRED_START = (
    r"requirements?|required(?: skills)?|must haves?|what you(?:['’]ll)? (?:need|bring)|qualifications?|"
    r"your profile|about you|who you are|anforderungen|dein profil|ihr profil|das bringst du mit"
)
_REQUIRED_END = (
    r"nice to haves?|bonus(?: points)?|preferred|a plus|pluses|benefits|perks|what we offer|we offer|"
    r"wir bieten|was wir bieten|von vorteil|w[üu]nschenswert"
)


def any_of(words: Iterable[str]) -> str:
    """A pattern matching any of the words literally; one matching nothing when there are none."""
    return "|".join(re.escape(word) for word in words) or r"(?!)"


def any_spelling(words: Iterable[str]) -> str:
    """As any_of, with any spacing where a word has a space and either apostrophe ("L.68/99", "dell’")."""
    return any_of(words).replace(r"\ ", r"\s*").replace("'", "['’]")


def whole_words(words: Iterable[str]) -> re.Pattern[str]:
    """Any of the words, spelled as any_spelling allows, not inside a longer word; case ignored."""
    return re.compile(rf"(?<!\w)(?:{any_spelling(words)})(?!\w)", re.IGNORECASE)


def named_groups[K: str](groups: Mapping[K, str]) -> str:
    """One named group per key, so a match's `lastgroup` says which key it found; none matching nothing."""
    return "|".join(f"(?P<{key}>{words})" for key, words in groups.items()) or r"(?!)"


class Vocabulary(NamedTuple):
    """Core's words with the installed packs' added, and the patterns several extractors share."""

    requirement: RequirementWords
    language: LanguageWords
    profile: ProfileWords
    contract: ContractWords
    resume: ResumeWords
    agency: AgencyWords
    reserved: ReservedWords
    practical: PracticalWords
    optional_words: str
    optional: re.Pattern[str]
    required_words: str
    native: str
    negation: re.Pattern[str]  # a negator ending the text before a mention, in the same sentence
    required_start: re.Pattern[str]
    required_end: re.Pattern[str]
    # code: (name, the words that name it)
    languages: dict[str, tuple[str, tuple[str, ...]]]
    code_by_name: dict[str, str]


def _languages(names: dict[str, list[str]]) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Core's language table with the packs' names added (a pack names only codes the table has)."""
    languages = dict(LANGUAGES)
    for code, words in names.items():
        name, known = languages[code]
        languages[code] = (name, (*known, *(word for word in words if word not in known)))
    return languages


@cache
def vocabulary() -> Vocabulary:
    """Built once, on first use: the installed packs are read through their entry points."""
    packs = installed_packs()
    requirement = union_words(RequirementWords(), *(pack.requirement_words for pack in packs))
    language = union_words(LanguageWords(), *(pack.language_words for pack in packs))
    optional_words = f"{_OPTIONAL_WORDS}|{any_of(requirement.optional)}"
    languages = _languages(language.names)
    return Vocabulary(
        requirement=requirement,
        language=language,
        profile=union_words(ProfileWords(), *(pack.profile_words for pack in packs)),
        contract=union_words(ContractWords(), *(pack.contract_words for pack in packs)),
        resume=union_words(ResumeWords(), *(pack.resume_words for pack in packs)),
        agency=union_words(AgencyWords(), *(pack.agency_words for pack in packs)),
        reserved=union_words(ReservedWords(), *(pack.reserved_words for pack in packs)),
        practical=union_words(PracticalWords(), *(pack.practical_words for pack in packs)),
        optional_words=optional_words,
        optional=re.compile(optional_words, re.IGNORECASE),
        required_words=f"{_REQUIRED_WORDS}|{any_of(requirement.required)}",
        native=f"{_NATIVE}|{any_of(language.native)}",
        negation=re.compile(
            rf"(?s:.*)(?:{_NEGATION}|(?<!\w)(?:{any_of(requirement.negations)})(?!\w))(?P<rest>[^.;\n]{{0,20}})$",
            re.IGNORECASE,
        ),
        required_start=re.compile(
            rf"\b(?:{_REQUIRED_START}|{any_of(requirement.required_headings)})\b", re.IGNORECASE
        ),
        required_end=re.compile(
            rf"\b(?:{_REQUIRED_END}|{any_of(requirement.closing_headings)})\b", re.IGNORECASE
        ),
        languages=languages,
        code_by_name={word: code for code, (_, words) in languages.items() for word in words},
    )


def negator_before(text: str, start: int) -> re.Match[str] | None:
    """The nearest negator ("not", "non", "escluso") shortly before a position, in its sentence."""
    return vocabulary().negation.search(text[max(0, start - NEGATION_REACH) : start])


def _never(text: str, start: int) -> None:
    return None


def first_mentions[K: str](
    text: str,
    patterns: Mapping[K, re.Pattern[str]],
    confidence: float,
    cancels: Callable[[str, int], object] = _never,
) -> list[Stated[K]]:
    """Each key whose pattern matches, quoting its first mention that `cancels` (a negator) does not."""
    found: list[Stated[K]] = []
    for key, pattern in patterns.items():
        quote = next((m[0] for m in pattern.finditer(text) if not cancels(text, m.start())), None)
        if quote:
            found.append(Stated(value=key, quote=quote, confidence=confidence))
    return found
