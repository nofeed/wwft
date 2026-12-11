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
            re.escape(normalize(alias)).replace(r"\ ", r"[\s-]+")
            for alias in sorted(skill.aliases, key=len, reverse=True)
        )
        return re.compile(rf"(?<![a-z0-9])(?:{words})(?![a-z0-9+#])", re.IGNORECASE)

    return {skill_id: pattern(skill) for skill_id, skill in taxonomy().items()}


def skill_spans(text: str) -> list[tuple[str, int, int]]:
    """(skill id, start, end) of every mention in the text as written, in order of appearance."""
    found = [(skill_id, m.start(), m.end()) for skill_id, p in _patterns().items() for m in p.finditer(text)]
    return sorted(found, key=lambda span: span[1])


def find_skills(text: str) -> dict[str, str]:
    """Skill id -> the words that named it, for every known skill the text mentions."""
    haystack = normalize(text)
    return {skill_id: m[0] for skill_id, pattern in _patterns().items() if (m := pattern.search(haystack))}


def canonical(name: str) -> str:
    """A known skill's id for any of its names or aliases; other skills are kept as written, lowercased."""
    found = find_skills(name)
    whole = [skill_id for skill_id, words in found.items() if words == normalize(name)]
    return whole[0] if whole else normalize(name)


def display(skill_id: str) -> str:
    skill = taxonomy().get(skill_id)
    return skill.name if skill else skill_id
