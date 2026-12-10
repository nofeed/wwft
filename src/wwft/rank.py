"""The match score: skills you have among those the job names, closeness to your resume, and recency."""

import re
from datetime import date
from typing import Any

from wwft import skills

KEYWORDS, SEMANTIC, RECENCY = 0.55, 0.35, 0.10
NEUTRAL = 0.5
FRESH_DAYS, STALE_DAYS = 14, 120


def recency(posted_at: str | None, today: date) -> float:
    if not posted_at:
        return NEUTRAL
    age = (today - date.fromisoformat(posted_at)).days
    return min(1.0, max(0.0, (STALE_DAYS - age) / (STALE_DAYS - FRESH_DAYS)))


def without_company(text: str, company: str | None) -> str:
    return re.sub(rf"(?<!\w){re.escape(company)}(?!\w)", " ", text, flags=re.IGNORECASE) if company else text


def keyword_match(job: dict[str, Any], mine: set[str]) -> tuple[float, list[str], list[str]]:
    """Share of the skills the job names that you have, smoothed so naming one skill proves little.

    The company's name is left out ("GitLab" is not a Git requirement), and so are skills nearly every
    job lists. (matched + 1) / (named + 2) is neutral when the job names none.
    """
    text = without_company(f"{job['title']}\n{job['description']}", job["company"])
    named = {s for s in skills.find_skills(text) if skills.taxonomy()[s].scored}
    matched, missing = sorted(named & mine), sorted(named - mine)
    return (len(matched) + 1) / (len(named) + 2), matched, missing


def scaled(values: dict[int, float]) -> dict[int, float]:
    """Min-max scale within this result set; all neutral when there's nothing to compare."""
    if len(values) < 2 or max(values.values()) == min(values.values()):
        return dict.fromkeys(values, NEUTRAL)
    low, high = min(values.values()), max(values.values())
    return {key: (value - low) / (high - low) for key, value in values.items()}


def score(job: dict[str, Any], mine: set[str], semantic: float, today: date) -> dict[str, Any]:
    keyword, matched, missing = keyword_match(job, mine)
    total = KEYWORDS * keyword + SEMANTIC * semantic + RECENCY * recency(job["posted_at"], today)
    return {
        "score": round(100 * total),
        "matched_skills": [skills.display(s) for s in matched],
        "missing_skills": [skills.display(s) for s in missing],
    }
