"""Rule-based prefill for the CLI: only values the resume states outright, each with its quote."""

import re

from wwft.claims import Claim, normalize
from wwft.packs import MarketPack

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
_CODE_BY_NAME = {name: code for code, names in LANGUAGE_NAMES.items() for name in names}
_LANG = "|".join(sorted(_CODE_BY_NAME, key=len, reverse=True))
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


def _level(raw: str) -> str:
    return raw.upper() if re.fullmatch(r"[ABC][12]", raw, re.IGNORECASE) else "native"


def spoken_languages(text: str) -> Claim | None:
    found: dict[str, tuple[str, str]] = {}
    for match in _LANG_THEN_LEVEL.finditer(text):
        found.setdefault(_CODE_BY_NAME[match[1].lower()], (_level(match[2]), match[0]))
    for match in _NATIVE_THEN_LANG.finditer(text):
        found.setdefault(_CODE_BY_NAME[match[2].lower()], ("native", match[0]))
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


def role_families(text: str, pack: MarketPack) -> Claim | None:
    haystack = normalize(text)
    hits: list[tuple[int, str, str]] = []
    for family in pack.role_families:
        words = {normalize(word) for locale_words in family.synonyms.values() for word in locale_words}
        counts = {word: len(re.findall(rf"\b{re.escape(word)}\b", haystack)) for word in sorted(words)}
        found = [word for word, count in counts.items() if count]
        if found:
            hits.append((sum(counts.values()), family.id, found[0]))
    if not hits:
        return None
    top = sorted(hits, key=lambda hit: -hit[0])[:MAX_ROLE_FAMILIES]
    return Claim(
        field="role_families", value=[fid for _, fid, _ in top], quotes=[quote for _, _, quote in top]
    )


def extract_claims(text: str, pack: MarketPack) -> list[Claim]:
    found = [spoken_languages(text), locations(text), remote(text), role_families(text, pack)]
    return [claim for claim in found if claim is not None]
