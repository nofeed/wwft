"""The match score (05): weighted parts, each unknown one left out, then the preferred stack boost."""

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from wwft import skills
from wwft.companies import without_company
from wwft.extraction.vocabulary import vocabulary
from wwft.packs.localities import Gazetteer, Locality
from wwft.pay import Compared, Floors, compare

if TYPE_CHECKING:
    from wwft.extraction.models import Extraction

NEUTRAL = 0.5
PREFERRED_POINTS = 10  # for the first preferred stack; each later one in the list gets less
IMPLIED_LANGUAGE_FIT = 0.25  # likely required, not stated: below neutral, above a stated miss
EARTH_KM = 6371.0
ACCEPTED_WORK_MODES = {"onsite": {"onsite", "hybrid"}, "remote": {"remote"}, "hybrid": {"hybrid", "remote"}}
# Work modes read from the ad's wording that the labelled set measures (pass bar 11); tests check the report.
MEASURED_WORK_MODES = frozenset({"hybrid", "remote"})


@dataclass(frozen=True)
class Profile:
    """What the score compares a job with; None is unknown."""

    weights: dict[str, int]
    skills: frozenset[str]
    preferred_stack: Sequence[str]
    remote: str | None
    spoken: dict[str, str] | None  # language -> CEFR level or native
    floors: Floors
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


def mode_acts(job: dict[str, Any]) -> bool:
    """A work mode the source states acts; one read from the ad's wording only once measured (R2)."""
    return not job["remote_evidence"] or job["remote"] in MEASURED_WORK_MODES


def location_fit(job: dict[str, Any], profile: Profile) -> float | None:
    mode, wanted = job["remote"], profile.remote
    if wanted in ACCEPTED_WORK_MODES and mode != "unknown" and mode not in ACCEPTED_WORK_MODES[wanted]:
        return 0.0 if mode_acts(job) else commute_fit(job, profile)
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


def language_code(language: str) -> str:
    """Extraction and flags name a language ("English"); your profile keeps its code."""
    return vocabulary().code_by_name[language.lower()]


def speaks(spoken: dict[str, str], language: str, level: str | None) -> bool:
    have = spoken.get(language_code(language))
    # CEFR codes sort in level order; native is above them all.
    return have is not None and (have == "native" or level is None or have >= level)


def language_fit(extraction: "Extraction", implied: set[str], profile: Profile) -> float | None:
    """Share of the required languages you speak at the stated level; lower when a language you lack is only
    implied (the languages named in the job's italian_likely_required flags)."""
    if profile.spoken is None:
        return None
    required = [found for found in extraction.spoken_languages if found.required == "required"]
    if required:
        return sum(speaks(profile.spoken, r.language, r.level) for r in required) / len(required)
    lacking = any(language_code(language) not in profile.spoken for language in implied)
    return IMPLIED_LANGUAGE_FIT if lacking else None


def salary_fit(job: dict[str, Any], profile: Profile) -> float | None:
    """Pay with no ad text around it has no stated unit, so it is not compared (as in the filter)."""
    found = compare(job["extraction"], profile.floors) if job["description"] else None
    return found.fit() if isinstance(found, Compared) else None


def score(job: dict[str, Any], profile: Profile, semantic: float | None, implied: set[str]) -> dict[str, Any]:
    """0 to 100. Only measured extractions act (B5): seniority and reserved category wait; evergreen has no
    score effect yet."""
    extraction = job["extraction"]
    keyword, matched, missing = keyword_match(job, profile.skills)
    parts = {
        "skill": keyword if semantic is None else (keyword + semantic) / 2,
        "location": location_fit(job, profile),
        "language": language_fit(extraction, implied, profile),
        "salary": salary_fit(job, profile),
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
