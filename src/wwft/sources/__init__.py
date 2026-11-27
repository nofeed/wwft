"""Job source adapters: the interface every source implements, and discovery through "wwft.sources".

A source package registers its adapter class as an entry point:

    [project.entry-points."wwft.sources"]
    mysource = "mypackage.adapter:MySource"
"""

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from datetime import date
from importlib.metadata import entry_points
from typing import ClassVar, Literal

import httpx
from pydantic import BaseModel, Field, HttpUrl

GROUP = "wwft.sources"
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")

RemoteType = Literal["onsite", "hybrid", "remote", "unknown"]


class SourceError(Exception):
    pass


class SearchQuery(BaseModel):
    query: str = ""
    countries: list[str] = Field(default_factory=list)
    remote: Literal["onsite", "hybrid", "remote", "any"] = "any"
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
    remote: RemoteType = "unknown"
    salary_min: float | None = None
    salary_max: float | None = None
    currency: str | None = None
    employment_type: str | None = None
    posted_at: date | None = None
    description: str = ""


class SourceAdapter(ABC):
    """One job source. Subclasses set the class attributes and implement `search`."""

    name: ClassVar[str]
    display_name: ClassVar[str]
    terms_url: ClassVar[str]
    legal_basis: ClassVar[str]
    key_fields: ClassVar[tuple[str, ...]] = ()

    def __init__(self, keys: Mapping[str, str], client: httpx.AsyncClient) -> None:
        self.keys = keys
        self.client = client

    @abstractmethod
    async def search(self, query: SearchQuery) -> list[JobListing]: ...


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
