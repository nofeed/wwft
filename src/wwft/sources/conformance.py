"""Conformance checks every source adapter must pass; call `check_adapter` from the adapter's tests."""

import re
from typing import get_args
from urllib.parse import urlparse

from wwft.packs import NAME_PATTERN
from wwft.sources import (
    DateKind,
    Filter,
    Job,
    Legality,
    SearchQuery,
    SourceAdapter,
    SourceInfo,
    normalise_context,
)

_MARKUP = re.compile(r"</?[a-z][^>]*>|&(?:[a-z]+|#\d+);", re.IGNORECASE)
_STRUCTURED_LINE = re.compile(r"^(?:Company|Location|Contract|Salary):", re.MULTILINE)


class ConformanceError(AssertionError):
    def __init__(self, adapter: type[SourceAdapter], problems: list[str]) -> None:
        super().__init__(f"{adapter.__name__} does not conform:\n- " + "\n- ".join(problems))
        self.problems = problems


def metadata_problems(adapter: type[SourceAdapter]) -> list[str]:
    info = getattr(adapter, "info", None)
    if not isinstance(info, SourceInfo):
        return ["info must be a SourceInfo"]
    problems = [
        f"{attr} must be a non-empty string"
        for attr in ("name", "legal_basis", "attribution")
        if not getattr(info, attr).strip()
    ]
    if info.credit is not None and (not info.credit.strip() or info.credit.splitlines() != [info.credit]):
        problems.append("credit, when set, must be one non-empty line")
    if not NAME_PATTERN.match(info.id):
        problems.append("id must be lowercase letters, digits and underscores")
    problems += [
        f"{attr} must be an https URL"
        for attr in ("homepage", "terms_url")
        if urlparse(getattr(info, attr)).scheme != "https"
    ]
    if info.legality not in get_args(Legality):
        problems.append(f"legality must be one of {', '.join(get_args(Legality))}")
    if info.date_kind not in get_args(DateKind):
        problems.append(f"date_kind must be one of {', '.join(get_args(DateKind))}")
    if info.rate_limit_per_minute <= 0:
        problems.append("rate_limit_per_minute must be positive")
    unknown = sorted(info.declared_filters - set(get_args(Filter)))
    if unknown:
        problems.append(f"unknown supported filters {unknown}")
    return problems


def result_problems(adapter: SourceAdapter, jobs: list[Job]) -> list[str]:
    source = adapter.info.id
    problems = [f"listing {job.source_id} has source {job.source!r}" for job in jobs if job.source != source]
    problems += [f"listing {job.source_id} url is not https" for job in jobs if job.url.scheme != "https"]
    problems += [
        f"listing {job.source_id} description is not plain text"
        for job in jobs
        if _MARKUP.search(job.description)
    ]
    problems += [
        f"listing {job.source_id} description repeats a structured field"
        for job in jobs
        if _STRUCTURED_LINE.search(job.description)
    ]
    ids = [job.source_id for job in jobs]
    if len(ids) != len(set(ids)):
        problems.append("source_id values must be unique within one search")
    return problems


async def check_adapter(adapter: SourceAdapter, query: SearchQuery) -> list[Job]:
    """Run one search on recorded HTTP fixtures, normalise it, raise ConformanceError on any problem."""
    problems = metadata_problems(type(adapter))
    raws = await adapter.search(query)
    if not isinstance(raws, list) or not all(isinstance(raw, dict) for raw in raws):
        raise ConformanceError(type(adapter), [*problems, "search must return a list of raw records (dicts)"])
    ctx = normalise_context(adapter.info, query)
    jobs = [adapter.normalise(raw, ctx) for raw in raws]
    if not all(isinstance(job, Job) for job in jobs):
        raise ConformanceError(type(adapter), [*problems, "normalise must return a Job"])
    problems += result_problems(adapter, jobs)
    if problems:
        raise ConformanceError(type(adapter), problems)
    return jobs
