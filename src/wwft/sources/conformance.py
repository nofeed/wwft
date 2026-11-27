"""Conformance checks every source adapter must pass; call `check_adapter` from the adapter's tests."""

from urllib.parse import urlparse

from wwft.sources import NAME_PATTERN, JobListing, SearchQuery, SourceAdapter


class ConformanceError(AssertionError):
    def __init__(self, adapter: type[SourceAdapter], problems: list[str]) -> None:
        super().__init__(f"{adapter.__name__} does not conform:\n- " + "\n- ".join(problems))
        self.problems = problems


def metadata_problems(adapter: type[SourceAdapter]) -> list[str]:
    problems = []
    for attr in ("name", "display_name", "terms_url", "legal_basis"):
        value = getattr(adapter, attr, None)
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{attr} must be a non-empty string")
    if isinstance(getattr(adapter, "name", None), str) and not NAME_PATTERN.match(adapter.name):
        problems.append("name must be lowercase letters, digits and underscores")
    if urlparse(getattr(adapter, "terms_url", "") or "").scheme != "https":
        problems.append("terms_url must be an https URL to the source's terms")
    return problems


def result_problems(adapter: SourceAdapter, results: object) -> list[str]:
    if not isinstance(results, list) or not all(isinstance(job, JobListing) for job in results):
        return ["search must return a list of JobListing"]
    problems = [
        f"listing {job.source_id} has source {job.source!r}" for job in results if job.source != adapter.name
    ]
    problems += [f"listing {job.source_id} url is not https" for job in results if job.url.scheme != "https"]
    ids = [job.source_id for job in results]
    if len(ids) != len(set(ids)):
        problems.append("source_id values must be unique within one search")
    return problems


async def check_adapter(adapter: SourceAdapter, query: SearchQuery) -> list[JobListing]:
    """Run one search (against recorded HTTP fixtures) and raise ConformanceError on any problem."""
    problems = metadata_problems(type(adapter))
    results = await adapter.search(query)
    problems += result_problems(adapter, results)
    if problems:
        raise ConformanceError(type(adapter), problems)
    return results
