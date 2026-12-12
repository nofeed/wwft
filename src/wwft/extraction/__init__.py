"""ML1: structured extraction from a listing with patterns and pack vocabularies, never a model call."""

from collections.abc import Mapping
from typing import Any

from wwft.extraction import employer, profile, requirements, spoken, vocabulary
from wwft.extraction import salary as pay
from wwft.extraction.employer import employer_and_agency
from wwft.extraction.language import ad_language
from wwft.extraction.models import Extraction
from wwft.extraction.profile import (
    contract_type,
    experience,
    min_experience_years,
    seniority_inferred,
    seniority_stated,
)
from wwft.extraction.region import region_restriction
from wwft.extraction.requirements import primary_stack, skills
from wwft.extraction.salary import salary
from wwft.extraction.spoken import spoken_languages
from wwft.sources import REMOTE_SCOPE, market_of

__all__ = ["Extraction", "clear_caches", "extract"]


def clear_caches() -> None:
    """Forget the words and patterns built from the installed packs; the next extraction reads them again."""
    for cached in (
        vocabulary.vocabulary,
        requirements._patterns,
        requirements._families,
        spoken._patterns,
        profile._patterns,
        employer._pack_words,
        pay._patterns,
    ):
        cached.cache_clear()


def company_name(job: Mapping[str, Any]) -> str | None:
    """The company without a board's tagline ("Pot-Pourrì | Fashion Home Lifestyle")."""
    return (job.get("company") or "").split(" | ")[0].strip() or None


def _with(text: str, line: str | None) -> str:
    return text if not line or line in text else f"{text}\n{line}"


def _company_line(job: Mapping[str, Any]) -> str | None:
    company = company_name(job)
    return f"Company: {company}" if company else None


def _number(value: float) -> str:
    return f"{value:f}".rstrip("0").rstrip(".")


def _pay_line(job: Mapping[str, Any]) -> str | None:
    """The adapter's structured pay as a "Salary:" line, which the ad's own pay words beat."""
    low, high, currency = job.get("salary_min"), job.get("salary_max"), job.get("currency")
    if low is not None and high is not None:
        amount = f"{_number(low)} - {_number(high)}"
    elif low is not None:
        amount = f"from {_number(low)}"
    elif high is not None:
        amount = f"up to {_number(high)}"
    else:
        return None
    return f"Salary: {amount} {currency}" if currency else f"Salary: {amount}"


def listing_text(job: Mapping[str, Any]) -> str:
    """The title and description, then the company and structured pay lines the text lacks."""
    return _with(_with(f"{job['title']}\n{job['description']}", _company_line(job)), _pay_line(job))


def pay_country(job: Mapping[str, Any]) -> str | None:
    """The job's country, else the market its search found it in: a pay convention is a market's."""
    markets = (market_of(listing.get("scope") or REMOTE_SCOPE) for listing in job.get("listings", []))
    return job.get("country") or next((m.upper() for m in markets if m != REMOTE_SCOPE), None)


def extract(job: Mapping[str, Any]) -> Extraction:
    """Each field with the exact words it comes from, or nothing: a wrong value counts worse than none.

    No reader sees the company line; the structured pay line is read only for the salary, whose basis may
    follow the convention of the job's country.
    """
    title, description = job["title"], job["description"]
    text, company = f"{title}\n{description}", company_name(job)
    employer, agency = employer_and_agency(text, company)
    years = experience(text)
    found = skills(title, description, company)
    pay, target = salary(_with(text, _pay_line(job)), pay_country(job))
    return Extraction(
        salary=pay,
        target_pay=target,
        seniority_stated=seniority_stated(title, text, company),
        seniority_inferred=seniority_inferred(years),
        min_experience_years=min_experience_years(years),
        ad_language=ad_language(description),
        contract_type=contract_type(text),
        employer=employer,
        agency_name=agency,
        skills=found,
        spoken_languages=spoken_languages(text),
        primary_stack=primary_stack(found, title, company),
        region_restriction=region_restriction(text),
    )
