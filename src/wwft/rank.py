"""The match score (05): weighted parts, each unknown one left out, then the stack and listing effects."""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from wwft import skills
from wwft.packs.localities import Gazetteer, Locality

if TYPE_CHECKING:
    from wwft.extraction.models import Extraction, Salary

NEUTRAL = 0.5
PREFERRED_POINTS = 10  # for the first preferred stack; each later one in the list gets less
EVERGREEN_POINTS = 10
RESERVED_POINTS = 10
RESERVED = frozenset({"l68_art1", "l68_art18"})
IMPLIED_LANGUAGE_FIT = 0.25  # likely required, not stated: below neutral, above a stated miss
EARTH_KM = 6371.0
ACCEPTED_WORK_MODES = {"onsite": {"onsite", "hybrid"}, "remote": {"remote"}, "hybrid": {"hybrid", "remote"}}


@dataclass(frozen=True)
class Profile:
    """What the score compares a job with; None is unknown."""

    weights: dict[str, int]
    skills: frozenset[str]
    preferred_stack: Sequence[str]
    remote: str | None
    spoken: dict[str, str] | None  # language -> CEFR level or native
    salary_floor: dict[str, Any] | None
    protected: bool = field(repr=False)  # sensitive: never in a log or a traceback
    places: Sequence[Locality]  # your locations, found in the gazetteer
    max_commute_km: int | None
    gazetteer: Gazetteer = field(compare=False, repr=False)


def without_company(text: str, company: str | None) -> str:
    pattern = rf"(?<!\w){re.escape(company)}(?!\w)" if company else r"(?!)"
    return re.sub(pattern, lambda m: " " * len(m[0]), text, flags=re.IGNORECASE)


def keyword_match(job: dict[str, Any], mine: frozenset[str]) -> tuple[float, list[str], list[str]]:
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


def preferred_points(named: set[str], preferred: Sequence[str]) -> float:
    """Points for the highest preferred stack the job names: the first gets all, the last 1/n of them."""
    place = next((i for i, skill in enumerate(preferred) if skill in named), None)
    return 0.0 if place is None else PREFERRED_POINTS * (len(preferred) - place) / len(preferred)


def location_fit(job: dict[str, Any], profile: Profile) -> float | None:
    mode, wanted = job["remote"], profile.remote
    if wanted in ACCEPTED_WORK_MODES and mode != "unknown" and mode not in ACCEPTED_WORK_MODES[wanted]:
        return 0.0
    if mode == "remote":
        return None if wanted is None else 1.0
    return commute_fit(job, profile)


def distance_km(a: Locality, b: Locality) -> float:
    """Great-circle distance (haversine)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a.lat, a.lon, b.lat, b.lon))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_KM * math.asin(math.sqrt(h))


def commute_fit(job: dict[str, Any], profile: Profile) -> float | None:
    """1 at one of your places, falling linearly to 0 at location.max_commute_km (14)."""
    if profile.max_commute_km is None or not profile.places or not job["location"]:
        return None
    where = profile.gazetteer.locate(job["location"])
    if where is None:
        return None
    km = min(distance_km(where, place) for place in profile.places)
    return max(0.0, 1 - km / profile.max_commute_km)


def _speaks(spoken: dict[str, str], language: str, level: str | None) -> bool:
    have = spoken.get(language)
    # CEFR codes sort in level order; native is above them all.
    return have is not None and (have == "native" or level is None or have >= level)


def language_fit(extraction: "Extraction", italian_implied: bool, profile: Profile) -> float | None:
    """Share of the required languages you speak at the stated level; lower when Italian is only implied."""
    if profile.spoken is None:
        return None
    required = [found for found in extraction.spoken_languages if found.required == "required"]
    if required:
        return sum(_speaks(profile.spoken, r.language, r.level) for r in required) / len(required)
    return IMPLIED_LANGUAGE_FIT if italian_implied and "it" not in profile.spoken else None


def _gross_yearly(pay: "Salary") -> bool:
    gross = pay.pay_basis == "employee_gross" if pay.pay_basis else pay.gross_net == "gross" or pay.ral
    return gross and pay.period == "year" and not pay.doubtful


def salary_fit(pay: "Salary | None", floor: dict[str, Any] | None) -> float | None:
    """1 when the whole range is at or above the floor, 0 when all of it is below, else the share above."""
    if floor is None or pay is None or pay.currency != floor["currency"] or not _gross_yearly(pay):
        return None
    amount: int = floor["amount"]
    low, top = pay.min, pay.max
    if top is not None and top < amount:
        return 0.0
    if low is not None and low >= amount:
        return 1.0
    if low is None or top is None:
        return None
    return (top - amount) / (top - low)


def listing_points(extraction: "Extraction", profile: Profile) -> float:
    """Evergreen ads rank lower; reserved posts rank higher for someone in the protected category."""
    points = -EVERGREEN_POINTS if extraction.evergreen and extraction.evergreen.value else 0.0
    reserved = extraction.reserved_category
    if profile.protected and reserved and reserved.value in RESERVED:
        points += RESERVED_POINTS
    return points


def score(
    job: dict[str, Any], profile: Profile, semantic: float | None, italian_implied: bool
) -> dict[str, Any]:
    """0 to 100. Seniority stays out until a ticket measures its extraction (B5)."""
    extraction = job["extraction"]
    keyword, matched, missing = keyword_match(job, profile.skills)
    parts = {
        "skill": keyword if semantic is None else (keyword + semantic) / 2,
        "location": location_fit(job, profile),
        "language": language_fit(extraction, italian_implied, profile),
        "salary": salary_fit(extraction.salary, profile.salary_floor),
    }
    known = {name: fit for name, fit in parts.items() if fit is not None}
    weight = sum(profile.weights[name] for name in known)
    fit = sum(profile.weights[name] * value for name, value in known.items()) / weight if weight else NEUTRAL
    points = 100 * fit + preferred_points({*matched, *missing}, profile.preferred_stack)
    points += listing_points(extraction, profile)
    return {
        "score": round(min(100.0, max(0.0, points))),
        "matched_skills": [skills.display(s) for s in matched],
        "missing_skills": [skills.display(s) for s in missing],
    }
