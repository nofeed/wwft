"""A global list of technologies with aliases; `stack` marks languages and platforms a job can require."""

import json
import re
from functools import cache
from importlib.resources import files

from pydantic import BaseModel

from wwft.claims import normalize


class Skill(BaseModel):
    id: str
    name: str
    aliases: list[str]
    stack: bool
    # Skills nearly every job lists (Git, Linux, SQL, CI/CD) say nothing about fit.
    scored: bool = True


@cache
def taxonomy() -> dict[str, Skill]:
    data = json.loads(files("wwft").joinpath("skills.json").read_text(encoding="utf-8"))
    return {item["id"]: Skill.model_validate(item) for item in data["skills"]}


@cache
def _patterns() -> dict[str, re.Pattern[str]]:
    def pattern(skill: Skill) -> re.Pattern[str]:
        words = "|".join(
            re.escape(normalize(alias)) for alias in sorted(skill.aliases, key=len, reverse=True)
        )
        return re.compile(rf"(?<![a-z0-9])(?:{words})(?![a-z0-9+#])")

    return {skill_id: pattern(skill) for skill_id, skill in taxonomy().items()}


def find_skills(text: str) -> dict[str, str]:
    """Skill id -> the words that named it, for every known skill the text mentions."""
    haystack = normalize(text)
    found = {}
    for skill_id, pattern in _patterns().items():
        match = pattern.search(haystack)
        if match:
            found[skill_id] = match[0]
    return found


def canonical(name: str) -> str:
    """A known skill's id for any of its names or aliases; other skills are kept as written, lowercased."""
    found = find_skills(name)
    whole = [skill_id for skill_id, words in found.items() if words == normalize(name)]
    return whole[0] if whole else normalize(name)


def display(skill_id: str) -> str:
    skill = taxonomy().get(skill_id)
    return skill.name if skill else skill_id


_REQUIRED_START = re.compile(
    r"\b(?:requirements?|required(?: skills)?|must haves?|what you(?:'ll)? (?:need|bring)|qualifications?|"
    r"your profile|about you|who you are|requisiti(?: richiesti)?|competenze richieste|cosa cerchiamo|"
    r"il tuo profilo|anforderungen|dein profil|ihr profil|das bringst du mit)\b",
    re.IGNORECASE,
)
_REQUIRED_END = re.compile(
    r"\b(?:nice to haves?|bonus(?: points)?|preferred|a plus|pluses|benefits|perks|what we offer|we offer|"
    r"costituisce un plus|sarà un plus|graditi?|offriamo|cosa offriamo|wir bieten|was wir bieten|"
    r"von vorteil|w[üu]nschenswert)\b",
    re.IGNORECASE,
)
REQUIRED_SECTION_CHARS = 1500


def required_section(description: str) -> str:
    """The description's requirements part: from its heading to the nice-to-haves or offer, if it has one."""
    start = _REQUIRED_START.search(description)
    if not start:
        return ""
    rest = description[start.end() : start.end() + REQUIRED_SECTION_CHARS]
    end = _REQUIRED_END.search(rest)
    return rest[: end.start()] if end else rest


_TITLE_ROLE_WORDS = re.compile(
    r"\b(?:developers?|dev|engineers?|programmator[ei]|sviluppator[ei]|sviluppatric[ei]"
    r"|back ?end|front ?end|full ?stack)\b"
)


def has_role_word(title: str) -> bool:
    """Whether a title names a developer role, so its stack words are requirements."""
    return bool(_TITLE_ROLE_WORDS.search(normalize(title)))


def required_stack(title: str, description: str) -> set[str]:
    """Languages and platforms the job requires: named in its title or its requirements section."""
    named = find_skills(title) | find_skills(required_section(description))
    return {skill_id for skill_id in named if taxonomy()[skill_id].stack}
