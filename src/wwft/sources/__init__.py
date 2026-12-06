"""Job source adapters: the interface every source implements, and discovery through "wwft.sources".

A source package registers its adapter class as an entry point:

    [project.entry-points."wwft.sources"]
    mysource = "mypackage.adapter:MySource"

An adapter declares what it covers: `countries` (code -> currency) it can search in, `remote` if it
carries remote jobs, or `ats` if it reads one company's career board at a time. Feed adapters set
`feed_interval`: they return their whole feed, which is cached and searched locally.
"""

import html
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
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

_REMOTE_WORDS = re.compile(r"\b(?:full(?:y)? remote|100% remote|remote first|da remoto|telelavoro)\b", re.I)
_HYBRID_WORDS = re.compile(r"\b(?:hybrid|ibrido|ibrida)\b", re.I)
_TAGS = re.compile(r"<[^>]+>")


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


class JobListing(BaseModel):
    source: str
    source_id: str
    url: HttpUrl
    title: str
    company: str | None = None
    location: str | None = None
    country: str | None = None
    remote: WorkMode = "unknown"
    hiring_region: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    currency: str | None = None
    employment_type: str | None = None
    posted_at: date | None = None
    description: str = ""
    raw: dict[str, Any] = Field(default_factory=dict, repr=False)


class SourceAdapter(ABC):
    """One job source. Subclasses set the class attributes and implement `search`."""

    name: ClassVar[str]
    display_name: ClassVar[str]
    terms_url: ClassVar[str]
    legal_basis: ClassVar[str]
    key_fields: ClassVar[tuple[str, ...]] = ()
    countries: ClassVar[Mapping[str, str]] = {}
    remote: ClassVar[bool] = False
    ats: ClassVar[str | None] = None
    feed_interval: ClassVar[timedelta | None] = None

    def __init__(self, keys: Mapping[str, str], client: httpx.AsyncClient) -> None:
        self.keys = keys
        self.client = client

    @abstractmethod
    async def search(self, query: SearchQuery) -> list[JobListing]: ...


def html_to_text(markup: str) -> str:
    return " ".join(html.unescape(_TAGS.sub(" ", markup)).split())


def work_mode(*texts: str | None) -> WorkMode:
    """On-site, hybrid or remote only when the listing says so; unknown otherwise."""
    joined = " ".join(text for text in texts if text)
    if _HYBRID_WORDS.search(joined):
        return "hybrid"
    if _REMOTE_WORDS.search(joined):
        return "remote"
    return "unknown"


def discover_sources() -> dict[str, type[SourceAdapter]]:
    found: dict[str, type[SourceAdapter]] = {}
    for entry in entry_points(group=GROUP):
        adapter = entry.load()
        if not (isinstance(adapter, type) and issubclass(adapter, SourceAdapter)):
            raise SourceError(f"entry point {entry.name} ({entry.value}) is not a SourceAdapter subclass")
        if entry.name != adapter.name:
            raise SourceError(f"entry point {entry.name} loads adapter named {adapter.name!r}")
        if entry.name in found:
            raise SourceError(f"two adapters are registered as {entry.name!r}")
        found[entry.name] = adapter
    return found
