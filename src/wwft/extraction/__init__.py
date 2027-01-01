"""ML1: structured extraction from a listing with patterns and pack vocabularies, never a model call."""

from collections.abc import Mapping
from typing import Any

from wwft.extraction import (
    agency,
    compliance,
    contract,
    employer,
    evergreen,
    practical,
    profile,
    requirements,
    reserved,
    spoken,
    vocabulary,
)
from wwft.extraction import salary as pay
from wwft.extraction.agency import agency_signals
from wwft.extraction.compliance import compliance_issues
from wwft.extraction.contract import contract_type, conversion_prospect, hours_per_week, working_time
from wwft.extraction.employer import employer_and_agency
from wwft.extraction.evergreen import open_application
from wwft.extraction.language import ad_language
from wwft.extraction.models import Extraction
from wwft.extraction.profile import experience, min_experience_years, seniority_inferred, seniority_stated
from wwft.extraction.region import region_restriction, residence
from wwft.extraction.requirements import primary_stack, skills
from wwft.extraction.reserved import reserved_category
from wwft.extraction.salary import pay_country, salary
from wwft.extraction.spoken import spoken_languages
from wwft.sources import PERIOD_WORDS

__all__ = ["Extraction", "clear_caches", "extract"]

# Bounds the patterns' linear but costly work on a hostile ad; real ads are under 10 KB.
DESCRIPTION_CHARS = 50_000


def clear_caches() -> None:
    """Forget the words and patterns built from the installed packs; the next extraction reads them again."""
    for cached in (
        vocabulary.vocabulary,
        agency._patterns,
        requirements._patterns,
        requirements._families,
        spoken._patterns,
        profile._patterns,
        contract._patterns,
        employer._pack_words,
        evergreen._patterns,
        pay._patterns,
        reserved._patterns,
        practical._patterns,
        compliance._patterns,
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
    """The adapter's structured pay with its stated period as a "Salary:" line; the ad's own pay words beat
    it. Pay with no stated period gets no line, so it is never compared with a floor."""
    low, high, currency = job.get("salary_min"), job.get("salary_max"), job.get("currency")
    period = PERIOD_WORDS.get(job.get("pay_period", ""))
    if period is None:
        return None
    if low is not None and high is not None:
        amount = f"{_number(low)} - {_number(high)}"
    elif low is not None:
        amount = f"from {_number(low)}"
    elif high is not None:
        amount = f"up to {_number(high)}"
    else:
        return None
    return f"Salary: {amount} {currency} {period}" if currency else f"Salary: {amount} {period}"


def listing_text(job: Mapping[str, Any]) -> str:
    """The title and description, then the company and structured pay lines the text lacks."""
    return _with(_with(f"{job['title']}\n{job['description']}", _company_line(job)), _pay_line(job))


def extract(job: Mapping[str, Any]) -> Extraction:
    """Each field with the exact words it comes from, or nothing: a wrong value counts worse than none.

    No reader sees the company line; the structured pay line is read only for the salary, whose basis may
    follow the convention of the job's country.
    """
    title, description = job["title"], job["description"][:DESCRIPTION_CHARS]
    text, company = f"{title}\n{description}", company_name(job)
    employer, agency = employer_and_agency(text, company)
    years = experience(text)
    found = skills(title, description, company)
    contracts = contract_type(text)
    pay, target = salary(_with(text, _pay_line(job)), pay_country(job), {c.value for c in contracts})
    return Extraction(
        salary=pay,
        target_pay=target,
        seniority_stated=seniority_stated(title, text, company),
        seniority_inferred=seniority_inferred(title, text, company, years),
        min_experience_years=min_experience_years(years),
        ad_language=ad_language(description),
        contract_type=contracts,
        working_time=working_time(text),
        hours_per_week=hours_per_week(text),
        conversion_prospect=conversion_prospect(text),
        reserved_category=reserved_category(text),
        practical=practical.practical(text),
        certificates=practical.certificates(text),
        evergreen=open_application(title, text),
        employer=employer,
        agency_name=agency,
        agency_signals=agency_signals(text),
        skills=found,
        spoken_languages=spoken_languages(text),
        primary_stack=primary_stack(found, title, company),
        region_restriction=region_restriction(text),
        residence=residence(text),
        compliance=compliance_issues(text, contracts),
    )
