"""Rule-based prefill for the CLI: only values the resume states outright, each with its quote."""

import re

from wwft.claims import Claim
from wwft.packs import RoleFamily, family_hits
from wwft.skills import find_skills

HEADER_LINES = 15
MAX_ROLE_FAMILIES = 4

LANGUAGE_NAMES = {
    "en": ("english", "inglese"),
    "it": ("italian", "italiano", "italiana"),
    "fr": ("french", "francese"),
    "de": ("german", "tedesco"),
    "es": ("spanish", "spagnolo"),
    "pt": ("portuguese", "portoghese"),
    "nl": ("dutch", "olandese"),
    "ru": ("russian", "russo"),
    "zh": ("chinese", "cinese"),
    "ja": ("japanese", "giapponese"),
    "ar": ("arabic", "arabo"),
}
CODE_BY_NAME = {name: code for code, names in LANGUAGE_NAMES.items() for name in names}
_LANG = "|".join(sorted(CODE_BY_NAME, key=len, reverse=True))
_NATIVE = r"native(?: speaker)?|mother tongue|madrelingua|lingua madre"
_LEVEL = rf"[ABC][12]|{_NATIVE}"
# The gap between a language and its level may not cross a sentence, a list item or another language.
_LANG_THEN_LEVEL = re.compile(
    rf"\b({_LANG})\b(?:(?!\b(?:{_LANG})\b)[^\n,;.]){{0,25}}?\b({_LEVEL})\b", re.IGNORECASE
)
_NATIVE_THEN_LANG = re.compile(rf"\b({_NATIVE})\b\W{{0,3}}({_LANG})\b", re.IGNORECASE)
_LOCATION = re.compile(
    r"^[ \t*_#-]*(?:location|based in|city|sede|residenza|città|domicilio)[ \t*_]*[:\-][ \t]*(.+?)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_REMOTE = re.compile(r"\b(?:fully remote|full remote|remote|da remoto)\b", re.IGNORECASE)


def cefr_level(raw: str) -> str:
    """A1..C2 in upper case, any native-speaker wording as "native", anything else unchanged."""
    if re.fullmatch(r"[ABC][12]", raw.strip(), re.IGNORECASE):
        return raw.strip().upper()
    return "native" if re.fullmatch(_NATIVE, raw.strip(), re.IGNORECASE) else raw.strip()


def spoken_languages(text: str) -> Claim | None:
    found: dict[str, tuple[str, str]] = {}
    for match in _LANG_THEN_LEVEL.finditer(text):
        found.setdefault(CODE_BY_NAME[match[1].lower()], (cefr_level(match[2]), match[0]))
    for match in _NATIVE_THEN_LANG.finditer(text):
        found.setdefault(CODE_BY_NAME[match[2].lower()], ("native", match[0]))
    if not found:
        return None
    value = [{"language": code, "level": level} for code, (level, _) in found.items()]
    return Claim(field="spoken_languages", value=value, quotes=[quote for _, quote in found.values()])


def locations(text: str) -> Claim | None:
    matches = list(_LOCATION.finditer(text))
    if not matches:
        return None
    return Claim(field="locations", value=[m[1] for m in matches], quotes=[m[0].strip() for m in matches])


def remote(text: str) -> Claim | None:
    header = "\n".join(text.splitlines()[:HEADER_LINES])
    match = _REMOTE.search(header)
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
