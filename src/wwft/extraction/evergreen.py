"""Whether a post is an open application, not a specific vacancy."""

import re
from functools import cache

from wwft.extraction.models import Stated
from wwft.extraction.vocabulary import any_spelling
from wwft.packs import installed_packs

CONFIDENCE = 0.9


@cache
def _patterns() -> tuple[re.Pattern[str], re.Pattern[str]]:
    """For the title, then for the whole text."""
    packs = installed_packs()
    anywhere = [phrase for pack in packs for phrase in pack.evergreen_phrases]
    title = anywhere + [phrase for pack in packs for phrase in pack.evergreen_title_phrases]
    return (
        re.compile(rf"(?<!\w)(?:{any_spelling(title)})(?!\w)", re.IGNORECASE),
        re.compile(rf"(?<!\w)(?:{any_spelling(anywhere)})(?!\w)", re.IGNORECASE),
    )


def open_application(title: str, text: str) -> Stated[bool] | None:
    """The first of the packs' phrases: "talent pool" in the title, "candidatura spontanea" anywhere."""
    in_title, anywhere = _patterns()
    match = in_title.search(title) or anywhere.search(text)
    return Stated(value=True, quote=match[0], confidence=CONFIDENCE) if match else None
