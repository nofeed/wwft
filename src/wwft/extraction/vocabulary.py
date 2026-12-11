"""The words that make something optional or required, and the language names, shared by the extractors."""

import re
from collections.abc import Iterable

OPTIONAL_WORDS = (
    r"nice[- ]to[- ]haves?|a plus|is a plus|are a plus|\bplus\b|a bonus|bonus|an advantage|preferred|"
    r"preferably|ideally|desirable|optional|would be great|gradit\w*|deseable|costituisce un plus|"
    r"sarà un plus|è un plus|preferenzial\w*|apprezzat\w*|von vorteil|w[üu]nschenswert|"
    r"not (?:required|needed)|non (?:è |sono )?richiest\w*|nicht erforderlich"
)
OPTIONAL = re.compile(OPTIONAL_WORDS, re.IGNORECASE)
REQUIRED_WORDS = (
    r"required|must|essential|mandatory|richiest\w*|obbligator\w*|necessari\w*|requisito|erforderlich|"
    r"zwingend|voraussetzung"
)
# Native-speaker wording, which counts as C2, and a CEFR level.
NATIVE = (
    r"native(?: speaker)?|mother tongue|madrelingua|lingua madre|muttersprach\w*|langue maternelle|"
    r"lengua materna|nativo"
)
CEFR = r"[ABC][12]"
# Skills whose bare name is also a common word: a mention counts only beside tech wording or other skills.
PROSE_SKILLS = frozenset({"spark"})
TECH_BEFORE = r"apache\s+$"
TECH_AFTER = r"^\s+(?:sql|streaming|mllib|jobs?|clusters?|applications?|dataframes?)\b"


def any_of(words: Iterable[str]) -> str:
    """A pattern matching any of the words literally; one matching nothing when there are none."""
    return "|".join(re.escape(word) for word in words) or r"(?!)"


REQUIRED_START = re.compile(
    r"\b(?:requirements?|required(?: skills)?|must haves?|what you(?:['’]ll)? (?:need|bring)|qualifications?|"
    r"your profile|about you|who you are|requisiti(?: richiesti)?|competenze richieste|cosa cerchiamo|"
    r"il tuo profilo|anforderungen|dein profil|ihr profil|das bringst du mit)\b",
    re.IGNORECASE,
)
REQUIRED_END = re.compile(
    r"\b(?:nice to haves?|bonus(?: points)?|preferred|a plus|pluses|benefits|perks|what we offer|we offer|"
    r"costituisce un plus|sarà un plus|graditi?|offriamo|cosa offriamo|wir bieten|was wir bieten|"
    r"von vorteil|w[üu]nschenswert)\b",
    re.IGNORECASE,
)

# code: (name, the words that name it in the languages ads are written in)
LANGUAGES: dict[str, tuple[str, tuple[str, ...]]] = {
    "en": ("English", ("english", "inglese", "englisch", "anglais", "inglés", "ingles")),
    "it": ("Italian", ("italian", "italiano", "italiana", "italienisch", "italien")),
    "de": ("German", ("german", "tedesco", "deutsch", "allemand", "alemán", "aleman")),
    "fr": (
        "French",
        (
            "french",
            "francese",
            "französisch",
            "franzoesisch",
            "francais",
            "français",
            "francés",
            "frances",
        ),
    ),
    "es": ("Spanish", ("spanish", "spagnolo", "spanisch", "espagnol", "español", "espanol")),
    "pt": ("Portuguese", ("portuguese", "portoghese", "portugiesisch", "portugais", "portugués")),
    "nl": ("Dutch", ("dutch", "olandese", "niederländisch", "néerlandais")),
    "ru": ("Russian", ("russian", "russo", "russisch")),
    "zh": ("Chinese", ("chinese", "cinese", "chinesisch", "mandarin")),
    "ja": ("Japanese", ("japanese", "giapponese", "japanisch")),
    "ar": ("Arabic", ("arabic", "arabo", "arabisch")),
}
CODE_BY_NAME = {word: code for code, (_, words) in LANGUAGES.items() for word in words}
