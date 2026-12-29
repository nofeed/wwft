"""Job source adapters: the protocol every source implements, and discovery through "wwft.sources".

A source package registers its adapter class as an entry point:

    [project.entry-points."wwft.sources"]
    mysource = "mypackage.adapter:MySource"

An adapter describes itself in `info`: the countries it covers (with per-country params), `remote` if it
carries remote jobs, or `ats` if it reads one company's career board at a time. `search` fetches raw
records through the client it is given, never httpx directly, and `normalise` maps each one to a Job
without inventing anything. Third-party adapters stay off until enabled.
"""

import html
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from http import HTTPStatus
from importlib.metadata import entry_points
from typing import Any, ClassVar, Literal, Protocol

import httpx
from pydantic import BaseModel, Field, HttpUrl

from wwft.packs import Company

GROUP = "wwft.sources"
REMOTE_SCOPE = "remote"

WorkMode = Literal["onsite", "hybrid", "remote", "unknown"]
PayPeriod = Literal["year", "month", "unknown"]
PERIOD_WORDS: dict[str, str] = {"year": "per year", "month": "per month"}
Legality = Literal["official_api", "public_feed", "permitted_by_terms"]
Origin = Literal["built-in", "contrib", "third-party"]
# What a source's own job date is: posted by the employer, created in its ATS, or listed on a job board.
DateKind = Literal["posted", "created", "listed"]
# Search filters an adapter can apply at the source; the core applies the rest locally.
Filter = Literal["query", "role_families", "locations", "remote", "salary_min", "posted_within_days"]
RawJob = dict[str, Any]

_TAG_NAME = re.compile(r"(/?)([a-zA-Z][a-zA-Z0-9]*)")
_SPACES = re.compile(r"\s+")
_SKIPPED_TAGS = {"script", "style"}
_BLOCK_TAGS = {
    "p", "div", "br", "ul", "ol", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd", "hr",
    "blockquote", "pre", "table", "section", "article", "header", "footer",
}  # fmt: skip
_CELL_TAGS = {"td", "th", "img"}
DEFAULT_BACKOFF_SECONDS = 60
MAX_BACKOFF_SECONDS = 3600
_REMOTE = re.compile(r"\bremote\b", re.IGNORECASE)
_ONLY = re.compile(r"\bonly\b", re.IGNORECASE)
_FILLER = re.compile(r"\b(?:full|fully|hybrid|flexible|job|only|first)\b|\b100\s*%", re.IGNORECASE)
_OFFICE_OPTION = re.compile(r"\bremote\s+or\b|\bor\s+remote\b", re.IGNORECASE)
_HYBRID = re.compile(r"\bhybrid\b", re.IGNORECASE)
_NOT_FULLY_REMOTE = re.compile(
    r"\b(?:hybrid|partial\w*|partly|semi|occasional\w*|days?|not?[ -]+(?:\w+ )?remote|"
    r"remote\W+not|non[ -]remote)\b|\b(?!100\b)\d+\s*%",
    re.IGNORECASE,
)
_NOT_A_PLACE = re.compile(r"on-?site|office|worldwide|anywhere", re.IGNORECASE)


def country_remote(country: str) -> str:
    """The scope of one country's remote jobs, e.g. it:remote."""
    return f"{country}:{REMOTE_SCOPE}"


def market_of(scope: str) -> str:
    """The country a scope searches: it for it and it:remote."""
    return scope.removesuffix(f":{REMOTE_SCOPE}")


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
    # The text the source's terms require next to each ad's link, shown there instead of its name.
    credit: str | None = None
    key_fields: tuple[str, ...] = ()
    countries: Mapping[str, Country] = field(default_factory=dict)
    remote: bool = False
    # A country source that can also be asked for one country's remote jobs, with no place (it:remote).
    remote_per_country: bool = False
    ats: str | None = None
    feed_interval: timedelta | None = None
    supported_filters: frozenset[Filter] = frozenset()
    # Regions the whole feed hires from; empty when only each listing says (read per listing).
    hiring_regions: tuple[str, ...] = ()
    # What Job.posted_at means for this source; only a source that states a posting date says "posted".
    date_kind: DateKind = "listed"

    def __post_init__(self) -> None:
        if self.feed_interval and "query" in self.declared_filters:
            raise SourceError(
                f"{self.id}: a source that applies the query cannot be cached on a feed interval"
            )

    @property
    def declared_filters(self) -> frozenset[Filter]:
        return self.supported_filters.union(
            *(c.supported_filters or frozenset() for c in self.countries.values())
        )

    @property
    def scopes(self) -> list[str]:
        """Countries it covers, plus the remote market or each country's remote jobs when it carries them."""
        per_country = [country_remote(c) for c in self.countries] if self.remote_per_country else []
        return [*self.countries, *([REMOTE_SCOPE] if self.remote else []), *per_country]

    def filters_for(self, scope: str) -> frozenset[Filter]:
        country = self.countries.get(market_of(scope))
        if country is None or country.supported_filters is None:
            return self.supported_filters
        return country.supported_filters


class SourceError(Exception):
    pass


class RateLimited(SourceError):
    def __init__(self, until: str) -> None:
        super().__init__(f"rate limited until {until}")
        self.until = until


# ValueError covers pydantic's ValidationError.
SOURCE_ERRORS = (httpx.HTTPError, TimeoutError, SourceError, ValueError, KeyError)


class SearchQuery(BaseModel):
    """What one adapter call should fetch: a country, the remote market, or one company board."""

    query: str = ""
    keywords: list[str] = Field(default_factory=list)
    country: str | None = None
    company: Company | None = None
    posted_within_days: int | None = Field(default=None, ge=1)
    # Place names as the market pack spells them (Milano); a source that filters by place sends these.
    locations: list[str] = Field(default_factory=list)
    max_locations: int | None = Field(default=None, ge=1)
    # Set for one country's remote jobs: words that find remote ads, sent with no place.
    remote_words: list[str] = Field(default_factory=list)
    limit: int = Field(default=50, ge=1, le=200)


@dataclass(frozen=True)
class NormaliseContext:
    """The query plus the facts of this call that a raw record doesn't carry."""

    query: SearchQuery
    country: str | None = None
    currency: str | None = None


def normalise_context(info: SourceInfo, query: SearchQuery) -> NormaliseContext:
    """What normalise needs for one call: the query's country and its currency."""
    country = info.countries.get(query.country or "")
    return NormaliseContext(
        query,
        country=query.country if country else None,
        currency=country.currency if country else None,
    )


def unique_by_id(records: list[RawJob]) -> list[RawJob]:
    """The first record of each id; a record without an id still reaches normalise, which skips it."""
    found: dict[str, RawJob] = {}
    for raw in records:
        found.setdefault(str(raw.get("id") or f"no id {len(found)}"), raw)
    return list(found.values())


class Client(Protocol):
    """The HTTP client an adapter gets: every request is recorded and counted against the source's budget."""

    async def get(self, url: str, params: Mapping[str, Any] | None = None) -> httpx.Response: ...

    async def post(self, url: str, json: Mapping[str, Any]) -> httpx.Response: ...

    def budget_left(self) -> int: ...


class Job(BaseModel):
    source: str
    source_id: str
    url: HttpUrl
    title: str
    company: str | None = None
    location: str | None = None
    country: str | None = None
    remote: WorkMode = "unknown"
    remote_evidence: list[str] | None = None  # the phrases that set remote, when wording did
    hiring_region: str | None = None
    stated_zone: str | None = None  # a time zone the ad states, kept apart from the region
    salary_min: float | None = None
    salary_max: float | None = None
    pay_period: PayPeriod = "year"  # "unknown" pay is shown, never compared with a floor
    currency: str | None = None
    employment_type: str | None = None
    posted_at: date | None = None  # the source's own date for the job, as its info.date_kind says
    updated_at: date | None = None
    description: str = ""
    raw: dict[str, Any] = Field(default_factory=dict, repr=False)


class SourceAdapter(ABC):
    info: ClassVar[SourceInfo]

    def __init__(self, keys: Mapping[str, str], client: Client) -> None:
        self.keys = keys
        self.client = client

    @abstractmethod
    async def search(self, query: SearchQuery) -> list[RawJob]:
        """Raw records; a paging adapter checks client.budget_left() before each next page."""

    @abstractmethod
    def normalise(self, raw: RawJob, ctx: NormaliseContext) -> Job:
        """Map one raw record to a Job; a value the record doesn't state stays empty.

        `description` is the listing as a page reader sees it (body, list sections, closing text) as plain
        text; pay, company and location go in their own fields only."""

    async def get(self, source_id: str, ctx: NormaliseContext) -> RawJob | None:
        """Optional: the full record, None when the source no longer has it (or gives no detail)."""
        return None

    async def is_live(self, job: Job, ctx: NormaliseContext) -> bool | None:
        """Optional: whether the source still lists the job; None when it can't tell."""
        return None

    def employer_hint(self, raw: RawJob, ctx: NormaliseContext) -> str | None:
        """Optional: the employer the record names, for employer resolution."""
        return None


@dataclass(frozen=True)
class Installed:
    adapter: type[SourceAdapter]
    origin: Origin
    version: str


def office_option(location: str) -> bool:
    """ "Remote or London"; "Remote US or Remote Canada" names two hiring places instead."""
    return bool(_OFFICE_OPTION.search(location)) and len(_REMOTE.findall(location)) == 1


def says_remote(location: str | None) -> bool:
    """A location that makes the job remote; "Not remote" or "hybrid, 2 days remote" does not."""
    text = location or ""
    return bool(_REMOTE.search(text)) and not _NOT_FULLY_REMOTE.search(text)


def stated_region(location: str | None) -> str | None:
    """A location that says where a remote hire may be ("Remote - UK", "UK only"); an office location
    ("London, United Kingdom"), an office option ("Remote or London") or filler ("Fully Remote",
    "Remote / Hybrid") says nothing about it."""
    text = (location or "").strip()
    places = _FILLER.sub("", _REMOTE.sub("", text)).strip(" -,:/()")
    if office_option(text):
        return None
    return text if places and (_REMOTE.search(text) or _ONLY.search(text)) else None


def work_mode_note(location: str | None) -> str | None:
    """What a remote location adds to the work mode: "hybrid" for "Remote / Hybrid", "office:<place>" for
    "Remote or <place>"; a work-mode word after "or" ("Remote or Onsite") is no place."""
    text = (location or "").strip()
    if not _REMOTE.search(text):
        return None
    if _HYBRID.search(text):
        return "hybrid"
    place = _OFFICE_OPTION.sub("", text).strip(" -,:/()") if office_option(text) else ""
    return None if _NOT_A_PLACE.fullmatch(place) or not place else f"office:{place}"


def day_of(stamp: str | None) -> date | None:
    """The calendar day of an ISO timestamp as the source wrote it, in its own zone."""
    return date.fromisoformat(stamp[:10]) if stamp else None


def html_to_text(markup: str) -> str:
    """HTML as a page reader sees it: one line per block, list items as "- " lines, no script or style.

    One pass with str.find, so unclosed tags or comments cost no more than the text they swallow."""
    parts: list[str] = []
    pos = 0
    close = -2  # the next ">" at or after the last "<", looked up once while it is still ahead

    def text(piece: str) -> str:
        return _SPACES.sub(" ", html.unescape(piece))

    while (start := markup.find("<", pos)) >= 0:
        if markup.startswith("<!--", start):
            end = markup.find("-->", start + 4)
            parts.append(text(markup[pos:start]))
            pos = len(markup) if end < 0 else end + 3
            continue
        if close != -1 and close < start:
            close = markup.find(">", start)
        named = _TAG_NAME.match(markup, start + 1)
        if close < 0:
            break
        if not (named or markup.startswith(("<!", "<?"), start)):  # a bare "<" as in "5 < 6"
            parts.append(text(markup[pos : start + 1]))
            pos = start + 1
            continue
        parts.append(text(markup[pos:start]))
        pos = close + 1
        closing, tag = (named.group(1), named.group(2).lower()) if named else ("", "")
        if tag in _SKIPPED_TAGS and not closing and markup[close - 1] != "/":
            closer = re.compile(f"</{tag}", re.IGNORECASE).search(markup, pos)
            pos = len(markup) if closer is None else closer.start()
        elif tag in _BLOCK_TAGS:
            parts.append("\n- " if tag == "li" and not closing else "\n")
        elif tag in _CELL_TAGS:
            parts.append(" ")
    parts.append(text(markup[pos:]))
    lines = (" ".join(line.split()) for line in "".join(parts).splitlines())
    return "\n".join(line for line in lines if line)


def retry_until(response: httpx.Response) -> datetime:
    """When a 429 lets requests resume: its Retry-After seconds from now, kept between 1 s and 1 h."""
    wait = response.headers.get("Retry-After", "")
    try:
        seconds = int(wait) if wait.isascii() and wait.isdecimal() else DEFAULT_BACKOFF_SECONDS
    except ValueError:  # more digits than int() reads
        seconds = DEFAULT_BACKOFF_SECONDS
    return datetime.now(UTC) + timedelta(seconds=min(max(seconds, 1), MAX_BACKOFF_SECONDS))


def checked(response: httpx.Response) -> httpx.Response:
    """The response, or RateLimited on a 429, or its HTTP error."""
    if response.status_code == HTTPStatus.TOO_MANY_REQUESTS:
        raise RateLimited(retry_until(response).isoformat(timespec="seconds"))
    return response.raise_for_status()


def origin(adapter: type[SourceAdapter]) -> Origin:
    if adapter.__module__.startswith("wwft.sources."):
        return "built-in"
    return "contrib" if adapter.__module__.startswith("wwft.contrib.") else "third-party"


def load_sources() -> tuple[dict[str, Installed], dict[str, str]]:
    """The adapters that load, and why each registration that doesn't was skipped (by entry point).

    Built-in adapters come first, so a third-party registration of the same id can't take their slot."""
    found: dict[str, Installed] = {}
    rejected: dict[str, str] = {}
    for entry in sorted(entry_points(group=GROUP), key=lambda e: (not e.module.startswith("wwft."), e.name)):
        try:
            adapter = entry.load()
            if not (isinstance(adapter, type) and issubclass(adapter, SourceAdapter)):
                raise SourceError(f"entry point {entry.name} ({entry.value}) is not a SourceAdapter subclass")
            if entry.name != adapter.info.id:
                raise SourceError(f"entry point {entry.name} loads adapter named {adapter.info.id!r}")
            if entry.name in found:
                raise SourceError(f"two adapters are registered as {entry.name!r}")
        except (ImportError, AttributeError, SourceError) as exc:
            rejected[entry.value] = str(exc)
            continue
        found[entry.name] = Installed(
            adapter, origin(adapter), entry.dist.version if entry.dist else "unknown"
        )
    return found, rejected


def discover_sources() -> dict[str, Installed]:
    return load_sources()[0]


def installed_infos() -> dict[str, SourceInfo]:
    return {name: found.adapter.info for name, found in discover_sources().items()}


def source_name(source: str, sources: dict[str, SourceInfo]) -> str:
    """A source's display name; its id once it is no longer installed."""
    info = sources.get(source)
    return info.name if info else source
