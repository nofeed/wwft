"""The match score (05): weighted parts, each unknown one left out, then the preferred stack boost."""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from wwft import skills
from wwft.languages import LANGUAGES
from wwft.packs.localities import Gazetteer, Locality

if TYPE_CHECKING:
    from wwft.extraction.models import Extraction, Salary

NEUTRAL = 0.5
PREFERRED_POINTS = 10  # for the first preferred stack; each later one in the list gets less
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
    salary_floor: dict[str, Any] | None  # the search's own, else your salary_floor
    part_time_floor: dict[str, Any] | None
    floor_tolerance_pct: float
    commute: "Commute | None"


@dataclass(frozen=True)
class Commute:
    """Your located places and how far you would travel from them (14)."""

    gazetteer: Gazetteer = field(compare=False, repr=False)
    places: Sequence[Locality]
    max_km: int

    def km(self, location: str) -> float | None:
        """Distance from the nearest of your places, when the location is found."""
        where = self.gazetteer.locate(location)
        return None if where is None else min(distance_km(where, place) for place in self.places)

    def reaches(self, location: str) -> bool:
        km = self.km(location)
        return km is not None and km <= self.max_km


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
    """1 at one of your places, falling linearly to 0 at location.max_commute_km."""
    commute = profile.commute
    km = commute.km(job["location"]) if commute and job["location"] else None
    return None if commute is None or km is None else max(0.0, 1 - km / commute.max_km)


def _speaks(spoken: dict[str, str], language: str, level: str | None) -> bool:
    """Extraction names the language ("English"); your profile keeps its code."""
    have = spoken.get(next(code for code, (name, _) in LANGUAGES.items() if name == language))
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
    return (pay.pay_basis == "employee_gross" or pay.ral) and pay.period == "year" and not pay.doubtful


def salary_fit(extraction: "Extraction", profile: Profile) -> float | None:
    """1 when the whole range is at or above the floor, 0 when all of it is below, else the share above.

    Part-time pay is compared only with part_time_floor; the floor allows salary.floor_tolerance_pct.
    """
    pay, time = extraction.salary, extraction.working_time
    floor = profile.part_time_floor if time and time.value == "part_time" else profile.salary_floor
    if floor is None or pay is None or pay.currency != floor["currency"] or not _gross_yearly(pay):
        return None
    amount: float = floor["amount"] * (1 - profile.floor_tolerance_pct / 100)
    low, top = pay.min, pay.max
    if top is not None and top < amount:
        return 0.0
    if low is not None and low >= amount:
        return 1.0
    if low is None or top is None:
        return None
    return (top - amount) / (top - low)


def score(
    job: dict[str, Any], profile: Profile, semantic: float | None, italian_implied: bool
) -> dict[str, Any]:
    """0 to 100. Only measured extractions act (B5): seniority, evergreen and reserved category wait."""
    extraction = job["extraction"]
    keyword, matched, missing = keyword_match(job, profile.skills)
    parts = {
        "skill": keyword if semantic is None else (keyword + semantic) / 2,
        "location": location_fit(job, profile),
        "language": language_fit(extraction, italian_implied, profile),
        "salary": salary_fit(extraction, profile),
    }
    known = {name: fit for name, fit in parts.items() if fit is not None}
    weight = sum(profile.weights[name] for name in known)
    fit = sum(profile.weights[name] * value for name, value in known.items()) / weight if weight else NEUTRAL
    points = 100 * fit + preferred_points({*matched, *missing}, profile.preferred_stack)
    return {
        "score": round(min(100.0, max(0.0, points))),
        "matched_skills": [skills.display(s) for s in matched],
        "missing_skills": [skills.display(s) for s in missing],
    }
