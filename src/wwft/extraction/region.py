"""Wording that limits where a remote hire may live ("must be based in the EU", "US only")."""

import re

from wwft.extraction.models import Stated
from wwft.extraction.vocabulary import negator_before

_BLOCS = r"US|USA|UK|EU|EMEA|LATAM|Europe|Canada"
_RESTRICTION = re.compile(
    r"(?:must|have to|need to) (?:be )?(?:based|located|resident|living) in [^.,;\n]{2,40}|"
    r"(?:only )?(?:open to|available to|for) (?:candidates|applicants) (?:based |located |"
    r"residing )?in [^.,;\n]{2,40}|"
    rf"\b(?:{_BLOCS})[- ]only\b|"
    r"(?:right|authori[sz]ation) to work in [^.,;\n]{2,30}",
    re.IGNORECASE,
)
# "Non EU citizens must be based in Italy": a negator naming a bloc qualifies people, not the restriction.
_BLOC_AFTER = re.compile(rf"\s*(?:{_BLOCS})", re.IGNORECASE)
CONFIDENCE = 0.7
_NAME = r"(?:U\.S\.(?:A\.)?|U\.K\.|[A-Z][\w'’-]*)"
_PLACE = rf"{_NAME}(?: (?:(?:of|de|di|del|della|sul|in) )?{_NAME}){{0,5}}"
# Case-sensitive, so the place ends where ordinary words start: "Italy" in "Italy with travel to Germany".
_RESIDENCE = re.compile(
    r"\b(?i:(?:must|have to|has to|needs? to|required to)(?: not)?|"
    r"only [^.;\n]{0,60}\b(?:candidates|applicants)) (?i:(?:currently|physically|permanently|already) )?"
    r"(?i:(?:be )?(?:(?:currently|physically|permanently|already) )?(?:a )?"
    r"(?:based|located|residents?|residing|living)|reside|live(?: and work)?)"
    r" (?i:(?P<outside>outside)(?: of)?|in|within|of) (?:either )?(?:the )?"
    rf"(?P<place>{_PLACE}(?:(?:,? (?:or|and|o|e|&) |, ?| ?/ ?| \()(?:the )?{_PLACE}){{0,8}})\)?"
    r"(?P<hours>(?i: time ?zones?| (?:business |working |office )?hours))?"
)
# The subject right before the verb: "Our servers must be located in Germany".
_NOT_PEOPLE = re.compile(
    r"\b(?:servers?|data|cent(?:er|re)s?|infrastructure|offices?|warehouses?|headquarters|hq|compan(?:y|ies)|"
    r"clients?|customers?|suppliers?|vendors?|partners?|accounts?)\s+$",
    re.IGNORECASE,
)


def _cancelled(text: str, start: int) -> bool:
    negator = negator_before(text, start)
    return negator is not None and not _BLOC_AFTER.match(negator["rest"])


def region_restriction(text: str) -> Stated[str] | None:
    match = next((m for m in _RESTRICTION.finditer(text) if not _cancelled(text, m.start())), None)
    return Stated(value=match[0].strip(), quote=match[0], confidence=CONFIDENCE) if match else None


def residence(text: str) -> list[Stated[str]]:
    """Each place the ad says you must live in; one it negates reads "not <place>"."""
    return [
        Stated(
            value=f"not {match['place']}" if _leaves_out(text, match) else match["place"],
            quote=match[0],
            confidence=CONFIDENCE,
        )
        for match in _RESIDENCE.finditer(text)
        if not (match["hours"] or _NOT_PEOPLE.search(text, max(0, match.start() - 60), match.start()))
    ]


def _leaves_out(text: str, match: re.Match[str]) -> bool:
    return bool(match["outside"]) or " not " in match[0] or _cancelled(text, match.start())
