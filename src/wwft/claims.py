"""Prefill claims: a value plus the resume quotes that state it, accepted only when every quote is found."""

import re
import unicodedata
from typing import Any

from pydantic import BaseModel, Field

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—−"), "-") | dict.fromkeys(map(ord, "‘’ʼ´`"), "'")
LINE_BREAK_HYPHEN = re.compile(r"(\w)-[ \t]*\n\s*(\w)")
SENTENCE_END = re.compile(r"[.!?;\n]")


class Claim(BaseModel):
    field: str
    value: Any
    quotes: list[str] = Field(min_length=1)


def normalize(text: str) -> str:
    """Fold ligatures, accents, hyphenation, dashes, apostrophes, case and whitespace."""
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "").translate(_DASHES)
    text = LINE_BREAK_HYPHEN.sub(r"\1\2", text).replace("-", " ")
    return " ".join(text.casefold().split())


def quotes_found(claim: Claim, resume_text: str) -> bool:
    haystack = normalize(resume_text)
    return all(normalize(quote) and normalize(quote) in haystack for quote in claim.quotes)


def phrase_pattern(phrase: str) -> re.Pattern[str]:
    """Whole-word match for a phrase, to search in text already passed through `normalize`."""
    return re.compile(rf"(?<!\w){re.escape(normalize(phrase))}(?!\w)")
