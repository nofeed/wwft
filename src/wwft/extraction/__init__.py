"""ML1: structured extraction from a listing with patterns and pack vocabularies, never a model call."""

from collections.abc import Mapping
from typing import Any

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

__all__ = ["Extraction", "extract"]


def company_name(job: Mapping[str, Any]) -> str | None:
    return (job.get("company") or "").strip() or None


def listing_text(job: Mapping[str, Any]) -> str:
    """The title and description, with the company as a "Company:" line when the text does not carry it."""
    text = f"{job['title']}\n{job['description']}"
    company = company_name(job)
    return text if not company or f"Company: {company}" in text else f"{text}\nCompany: {company}"


def extract(job: Mapping[str, Any]) -> Extraction:
    """Each field with the exact words it comes from, or nothing: a wrong value counts worse than none."""
    title, description = job["title"], job["description"]
    text, company = listing_text(job), company_name(job)
    employer, agency = employer_and_agency(text, company)
    years = experience(text)
    found = skills(title, description, company)
    return Extraction(
        salary=salary(text),
        seniority_stated=seniority_stated(title, text, company),
        seniority_inferred=seniority_inferred(years),
        min_experience_years=min_experience_years(years),
        ad_language=ad_language(description),
        contract_type=contract_type(text),
        employer=employer,
        agency_name=agency,
        skills=found,
        spoken_languages=spoken_languages(text),
        primary_stack=primary_stack(found),
        region_restriction=region_restriction(text),
    )
