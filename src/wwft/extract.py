"""Rule-based prefill for the CLI: only values the resume states outright, each with its quote."""

import re
from functools import cache
from typing import NamedTuple

from wwft.claims import Claim
from wwft.extraction.vocabulary import CEFR, any_of, vocabulary
from wwft.packs import ResumeWords, RoleFamily, family_hits, installed_packs, union_words
from wwft.skills import find_skills

HEADER_LINES = 15
MAX_ROLE_FAMILIES = 4
_LOCATION_LABELS = r"location|based in|city"
_REMOTE = r"fully remote|full remote|remote"


class _Patterns(NamedTuple):
    lang_then_level: re.Pattern[str]
    native_then_lang: re.Pattern[str]
    location: re.Pattern[str]
    remote: re.Pattern[str]


@cache
def _patterns() -> _Patterns:
    """Core's words and the installed packs'."""
    found = vocabulary()
    words = union_words(ResumeWords(), *(pack.resume_words for pack in installed_packs()))
    lang = "|".join(sorted(found.code_by_name, key=len, reverse=True))
    return _Patterns(
        # The gap between a language and its level may not cross a sentence, a list item or another language.
        lang_then_level=re.compile(
            rf"\b({lang})\b(?:(?!\b(?:{lang})\b)[^\n,;.]){{0,25}}?\b({CEFR}|{found.native})\b", re.IGNORECASE
        ),
        native_then_lang=re.compile(rf"\b({found.native})\b\W{{0,3}}({lang})\b", re.IGNORECASE),
        location=re.compile(
            rf"^[ \t*_#-]*(?:{_LOCATION_LABELS}|{any_of(words.location_labels)})"
            r"[ \t*_]*[:\-][ \t]*(.+?)[ \t]*$",
            re.IGNORECASE | re.MULTILINE,
        ),
        remote=re.compile(rf"\b(?:{_REMOTE}|{any_of(words.remote)})\b", re.IGNORECASE),
    )


def cefr_level(raw: str) -> str:
    """A1..C2 in upper case, any native-speaker wording as "native", anything else unchanged."""
    if re.fullmatch(CEFR, raw.strip(), re.IGNORECASE):
        return raw.strip().upper()
    return "native" if re.fullmatch(vocabulary().native, raw.strip(), re.IGNORECASE) else raw.strip()


def spoken_languages(text: str) -> Claim | None:
    patterns, code_by_name = _patterns(), vocabulary().code_by_name
    found: dict[str, tuple[str, str]] = {}
    for match in patterns.lang_then_level.finditer(text):
        found.setdefault(code_by_name[match[1].lower()], (cefr_level(match[2]), match[0]))
    for match in patterns.native_then_lang.finditer(text):
        found.setdefault(code_by_name[match[2].lower()], ("native", match[0]))
    if not found:
        return None
    value = [{"language": code, "level": level} for code, (level, _) in found.items()]
    return Claim(field="spoken_languages", value=value, quotes=[quote for _, quote in found.values()])


def locations(text: str) -> Claim | None:
    matches = list(_patterns().location.finditer(text))
    if not matches:
        return None
    return Claim(field="locations", value=[m[1] for m in matches], quotes=[m[0].strip() for m in matches])


def remote(text: str) -> Claim | None:
    header = "\n".join(text.splitlines()[:HEADER_LINES])
    match = _patterns().remote.search(header)
    return Claim(field="remote", value="remote", quotes=[match[0]]) if match else None


def role_families(text: str, families: list[RoleFamily]) -> Claim | None:
    top = family_hits(text, families)[:MAX_ROLE_FAMILIES]
    if not top:
        return None
    return Claim(
        field="role_families", value=[fid for _, fid, _ in top], quotes=[quote for _, _, quote in top]
    )


def skills(text: str) -> Claim | None:
    found = find_skills(text)
    return Claim(field="skills", value=list(found), quotes=list(found.values())) if found else None


def extract_claims(text: str, families: list[RoleFamily]) -> list[Claim]:
    found = [
        spoken_languages(text),
        locations(text),
        remote(text),
        role_families(text, families),
        skills(text),
    ]
    return [claim for claim in found if claim is not None]
