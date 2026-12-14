"""Whether a post is an open application, not a specific vacancy."""

import re
from functools import cache

from wwft.extraction.models import Stated
from wwft.extraction.vocabulary import any_spelling
from wwft.packs import installed_packs

CONFIDENCE = 0.9


@cache
def _pattern() -> re.Pattern[str]:
    phrases = [phrase for pack in installed_packs() for phrase in pack.evergreen_phrases]
    return re.compile(rf"(?<!\w)(?:{any_spelling(phrases)})(?!\w)", re.IGNORECASE)


def open_application(text: str) -> Stated[bool] | None:
    """The first of the packs' phrases in the title or text: "candidatura spontanea", "talent pool"."""
    match = _pattern().search(text)
    return Stated(value=True, quote=match[0], confidence=CONFIDENCE) if match else None
