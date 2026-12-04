"""Job source adapters: the protocol every source implements, and discovery through "wwft.sources".

A source package registers its adapter class as an entry point:

    [project.entry-points."wwft.sources"]
    mysource = "mypackage.adapter:MySource"

An adapter describes itself in `info`: the countries it covers (with per-country params), `remote` if it
carries remote jobs, or `ats` if it reads one company's career board at a time. `search` fetches raw
records and `normalise` maps each one to a Job without inventing anything. Third-party adapters stay off
until enabled.
"""

import html
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from importlib.metadata import entry_points
from typing import Any, ClassVar, Literal

import httpx
from pydantic import BaseModel, Field, HttpUrl, ValidationError

from wwft.packs import Company

GROUP = "wwft.sources"
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
REMOTE_SCOPE = "remote"

WorkMode = Literal["onsite", "hybrid", "remote", "unknown"]
Legality = Literal["official_api", "public_feed", "permitted_by_terms"]
Origin = Literal["built-in", "contrib", "third-party"]
# Search filters an adapter can apply at the source; the core applies the rest locally.
Filter = Literal["query", "role_families", "locations", "remote", "salary_min", "posted_within_days"]
RawJob = dict[str, Any]

_TAGS = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Country:
    currency: str
    supported_filters: frozenset[Filter] | None = None  # None: the adapter's own supported_filters


@dataclass(frozen=True)
class SourceInfo:
    id: str
    name: str
    homepage: str
    terms_url: str
    legality: Legality
    legal_basis: str
    attribution: str
    rate_limit_per_minute: float
    key_fields: tuple[str, ...] = ()
    countries: Mapping[str, Country] = field(default_factory=dict)
    remote: bool = False
    ats: str | None = None
    feed_interval: timedelta | None = None
    supported_filters: frozenset[Filter] = frozenset()

    def filters_for(self, scope: str) -> frozenset[Filter]:
        country = self.countries.get(scope)
        if country is None or country.supported_filters is None:
            return self.supported_filters
        return country.supported_filters


class SourceError(Exception):
    pass


SOURCE_ERRORS = (httpx.HTTPError, TimeoutError, SourceError, ValidationError, ValueError, KeyError)


class SearchQuery(BaseModel):
    """What one adapter call should fetch: a country, the remote market, or one company board."""

    query: str = ""
    keywords: list[str] = Field(default_factory=list)
    country: str | None = None
    company: Company | None = None
    posted_within_days: int | None = Field(default=None, ge=1)
    limit: int = Field(default=50, ge=1, le=200)


class Job(BaseModel):
    source: str
    source_id: str
    url: HttpUrl
    title: str
    company: str | None = None
    location: str | None = None
    country: str | None = None
    remote: WorkMode = "unknown"
    remote_evidence: str | None = None
    hiring_region: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    currency: str | None = None
    employment_type: str | None = None
    posted_at: date | None = None
    description: str = ""
    raw: dict[str, Any] = Field(default_factory=dict, repr=False)


class SourceAdapter(ABC):
    info: ClassVar[SourceInfo]

    def __init__(self, keys: Mapping[str, str], client: httpx.AsyncClient) -> None:
        self.keys = keys
        self.client = client

    @abstractmethod
    async def search(self, query: SearchQuery) -> list[RawJob]: ...

    @abstractmethod
    def normalise(self, raw: RawJob, query: SearchQuery) -> Job:
        """Map one raw record to a Job; a value the record doesn't state stays empty."""


@dataclass(frozen=True)
class Installed:
    adapter: type[SourceAdapter]
    origin: Origin
    version: str


def html_to_text(markup: str) -> str:
    return " ".join(html.unescape(_TAGS.sub(" ", markup)).split())


def origin(adapter: type[SourceAdapter]) -> Origin:
    if adapter.__module__.startswith("wwft.sources."):
        return "built-in"
    return "contrib" if adapter.__module__.startswith("wwft.contrib.") else "third-party"


def discover_sources() -> dict[str, Installed]:
    found: dict[str, Installed] = {}
    for entry in entry_points(group=GROUP):
        adapter = entry.load()
        if not (isinstance(adapter, type) and issubclass(adapter, SourceAdapter)):
            raise SourceError(f"entry point {entry.name} ({entry.value}) is not a SourceAdapter subclass")
        if entry.name != adapter.info.id:
            raise SourceError(f"entry point {entry.name} loads adapter named {adapter.info.id!r}")
        if entry.name in found:
            raise SourceError(f"two adapters are registered as {entry.name!r}")
        version = entry.dist.version if entry.dist else "unknown"
        found[entry.name] = Installed(adapter, origin(adapter), version)
    return found
