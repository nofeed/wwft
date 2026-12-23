"""Market packs: what one country needs, discovered through the "wwft.markets" entry-point group.

Every entry point registered under a pack id contributes to that pack: the first found defines it, the
rest add families, synonyms and word lists. A merge never removes anything. Each package states the market
API range it needs under "wwft.market_api", read before its code is imported.
"""

import json
import re
from functools import cached_property
from importlib.metadata import Distribution, EntryPoint, distributions
from pathlib import Path
from typing import Annotated, Any, Literal

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from wwft.claims import normalize
from wwft.eligibility import hiring_places, place_keys
from wwft.languages import LANGUAGES
from wwft.messages import t
from wwft.paths import resolve_paths

GROUP = "wwft.markets"
API_GROUP = "wwft.market_api"
MARKET_API = "1.1"
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


def _has_words(text: str) -> str:
    if not re.search(r"\w", text):
        raise ValueError("has no letters or digits")
    return text


# Text with a letter or digit ("-" or "!!!" would match everything once normalised).
NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(_has_words)]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


class PackError(Exception):
    pass


class RoleFamily(BaseModel):
    id: str = Field(pattern=NAME_PATTERN.pattern)
    name: str
    description: str
    synonyms: dict[str, list[NonEmpty]]
    keywords: list[str] = Field(default_factory=list)
    # A subfamily names its group (backend -> it); a job in the group but no subfamily is "unclear".
    group: str | None = None
    # ISCO-08 codes this family covers; `wwft pack build` fills in the ESCO occupations under them.
    isco: list[str] = Field(default_factory=list)

    def words(self) -> set[str]:
        return {normalize(word) for locale_words in self.synonyms.values() for word in locale_words}

    @model_validator(mode="after")
    def _names_something(self) -> "RoleFamily":
        if not self.words():
            raise ValueError(f"role family {self.id} has no synonyms")
        return self

    @cached_property
    def pattern(self) -> re.Pattern[str]:
        words = sorted(self.words(), key=len, reverse=True)
        return re.compile(rf"\b(?:{'|'.join(re.escape(word) for word in words)})\b")


class Company(BaseModel):
    name: str
    ats: str
    slug: str
    # Lever serves each board from one host: "eu" (api.eu.lever.co) or "global"; None means try both.
    region: Literal["eu", "global"] | None = None


class Named(BaseModel):
    name: str
    aliases: list[str] = Field(default_factory=list)

    def names(self) -> list[str]:
        return [self.name, *self.aliases]


class Place(Named):
    region: str | None = None  # a city's region; None for a region itself


class Municipality(Named):
    province: str  # its province's code (MI)
    lat: float
    lon: float


class Province(BaseModel):
    name: str
    capitals: list[str] = Field(min_length=1)  # the province stands at their mean coordinates


class Area(Named):
    """A name for the provinces around somewhere (Brianza, hinterland milanese)."""

    provinces: list[str] = Field(min_length=1)


class AreaPhrases(BaseModel):
    """Wording that widens a place, "{place}" standing for it: "zona {place}", "{place} e provincia"."""

    model_config = ConfigDict(extra="forbid")

    around: list[Annotated[str, StringConstraints(pattern=r"\{place\}")]] = Field(default_factory=list)
    province: list[Annotated[str, StringConstraints(pattern=r"\{place\}")]] = Field(default_factory=list)


class WorkModePhrases(BaseModel):
    model_config = ConfigDict(extra="forbid")

    remote: list[NonEmpty] = Field(default_factory=list)
    hybrid: list[NonEmpty] = Field(default_factory=list)
    # Remote words: hybrid when a share sits a few words away in their sentence, else remote. A share is a
    # count ("2", count_words) before day_words or out_of ("3 su 5"), a share word ("parziale") or a
    # percentage under 100.
    partial_remote: list[NonEmpty] = Field(default_factory=list)
    count_words: list[NonEmpty] = Field(default_factory=list)
    day_words: list[NonEmpty] = Field(default_factory=list)
    out_of: list[NonEmpty] = Field(default_factory=list)
    share_words: list[NonEmpty] = Field(default_factory=list)


SalaryPeriod = Literal["year", "month", "day", "hour"]
PaymentsPerYear = Literal[12, 13, 14]
CefrLevel = Literal["A1", "A2", "B1", "B2", "C1", "C2"]
Seniority = Literal["intern", "entry", "junior", "mid", "senior", "lead", "manager", "director", "executive"]


class PayWords(BaseModel):
    """The words extraction reads pay by, matched literally."""

    model_config = ConfigDict(extra="forbid")

    keywords: list[NonEmpty] = Field(default_factory=list)
    # What may sit between a salary word and its amount ("compresa tra").
    lead: list[NonEmpty] = Field(default_factory=list)
    # What joins a range's two ends.
    joins: list[NonEmpty] = Field(default_factory=list)
    # A one-sided amount: "from" (a minimum) and "up to" (a maximum).
    open_min: list[NonEmpty] = Field(default_factory=list)
    open_max: list[NonEmpty] = Field(default_factory=list)
    # Read as word starts: "brutto" also in "Bruttogehalt".
    gross: list[NonEmpty] = Field(default_factory=list)
    net: list[NonEmpty] = Field(default_factory=list)
    period_after: dict[SalaryPeriod, list[NonEmpty]] = Field(default_factory=dict)
    period_before: dict[SalaryPeriod, list[NonEmpty]] = Field(default_factory=dict)
    # A period word that names the period only right after the amount ("40 € ora").
    period_attached: dict[SalaryPeriod, list[NonEmpty]] = Field(default_factory=dict)
    # A word after a number that makes it thousands, like "k" ("35 mila").
    thousands: list[NonEmpty] = Field(default_factory=list)
    # Amounts that are not pay: the words after them ("dipendenti") and before them ("fatturato").
    not_pay_after: list[NonEmpty] = Field(default_factory=list)
    not_pay_before: list[NonEmpty] = Field(default_factory=list)
    # Before an amount: a target that includes variable pay ("RAL + variabile"), an allowance ("rimborso
    # spese"). An internship word in the figure's clause makes it a stipend.
    target: list[NonEmpty] = Field(default_factory=list)
    stipend: list[NonEmpty] = Field(default_factory=list)
    internship: list[NonEmpty] = Field(default_factory=list)
    # Bare words that label only a priced amount ("Fisso 1.200 €", not "Orario fisso 9-18").
    labels: list[NonEmpty] = Field(default_factory=list)
    # Anywhere in the ad: the pay is a self-employed fee ("partita IVA").
    freelance: list[NonEmpty] = Field(default_factory=list)
    # Anywhere in the ad: a yearly figure is the actual part-time pay, not its full-time equivalent. A space
    # also matches a hyphen; {hours} is any number.
    part_time_pay: list[NonEmpty] = Field(default_factory=list)
    # The stated number of payments a year ("14 mensilità").
    payments: dict[Annotated[PaymentsPerYear, BeforeValidator(int)], list[NonEmpty]] = Field(
        default_factory=dict
    )


class AgencyWords(BaseModel):
    """The words employer resolution reads an agency's post by, matched literally."""

    model_config = ConfigDict(extra="forbid")

    # The line an authorised staffing agency prints ("Aut. Min."): the poster is an agency.
    authorisation: list[NonEmpty] = Field(default_factory=list)
    # The client hires the candidate itself; the agency only recruits.
    direct_hire: list[NonEmpty] = Field(default_factory=list)
    # What the agency does: leases staff, or only recruits (then the client hires the candidate itself).
    somministrazione: list[NonEmpty] = Field(default_factory=list)
    ricerca_selezione: list[NonEmpty] = Field(default_factory=list)
    staff_leasing: list[NonEmpty] = Field(default_factory=list)
    # Words that describe a client without naming it ("azienda cliente", "primaria").
    client_words: list[NonEmpty] = Field(default_factory=list)
    # Verbs that make a mention of a client a recruiting one ("ricerchiamo per conto di Acme").
    recruiting: list[NonEmpty] = Field(default_factory=list)


class ReservedWords(BaseModel):
    """The words extraction reads a post reserved for the protected categories by, matched literally."""

    model_config = ConfigDict(extra="forbid")

    # The law or the category it protects ("L. 68/99", "categorie protette").
    subject: list[NonEmpty] = Field(default_factory=list)
    # Just before the subject: the post is open to it, not reserved ("rivolta anche").
    open_also: list[NonEmpty] = Field(default_factory=list)
    # Word starts that make a sentence naming the subject a restriction ("riservat", "iscritt"), and wording
    # that makes it a preference or a citation instead ("titolo preferenziale", "903/77").
    restricts: list[NonEmpty] = Field(default_factory=list)
    preference: list[NonEmpty] = Field(default_factory=list)
    # What names the law's article before its number ("art.").
    article: list[NonEmpty] = Field(default_factory=list)


class PracticalWords(BaseModel):
    """The practical requirements extraction flags with their quote, never as skills, matched literally."""

    model_config = ConfigDict(extra="forbid")

    driving_licence: list[NonEmpty] = Field(default_factory=list)
    own_car: list[NonEmpty] = Field(default_factory=list)
    shifts: list[NonEmpty] = Field(default_factory=list)
    nights_weekends: list[NonEmpty] = Field(default_factory=list)
    travel: list[NonEmpty] = Field(default_factory=list)
    on_call_duty: list[NonEmpty] = Field(default_factory=list)
    # certificate name -> the words that name it ("HACCP", "muletto")
    certificates: dict[str, list[NonEmpty]] = Field(default_factory=dict)


class ComplianceWords(BaseModel):
    """The words extraction reads wording an ad may not lawfully use by, matched literally (finding 19)."""

    model_config = ConfigDict(extra="forbid")

    # Beside the age words, what starts an age limit here only ("giovani"; "under 30" needs no unit); a
    # maximum ("massima") makes a lone 18 one. Programmes the law ties to an age, like apprenticeship, are
    # exempt ("Garanzia Giovani").
    young: list[NonEmpty] = Field(default_factory=list)
    no_unit: list[NonEmpty] = Field(default_factory=list)
    maximum: list[NonEmpty] = Field(default_factory=list)
    exempt: list[NonEmpty] = Field(default_factory=list)
    # No limit: right after an age word ("età media"), right before a lone number ("giovani da 15 anni"), or
    # after the years ("max 10 anni nel ruolo").
    not_limit: list[NonEmpty] = Field(default_factory=list)
    since: list[NonEmpty] = Field(default_factory=list)
    not_age_after: list[NonEmpty] = Field(default_factory=list)
    appearance: list[NonEmpty] = Field(default_factory=list)
    photo: list[NonEmpty] = Field(default_factory=list)
    current_salary: list[NonEmpty] = Field(default_factory=list)
    asks_candidate_to_pay: list[NonEmpty] = Field(default_factory=list)


class PageWords(BaseModel):
    """The words the page check reads a job page by, matched literally."""

    model_config = ConfigDict(extra="forbid")

    apply: list[NonEmpty] = Field(default_factory=list)
    closed: list[NonEmpty] = Field(default_factory=list)


class RequirementWords(BaseModel):
    """The words extraction reads a requirement's weight and a listing's parts by, matched literally."""

    model_config = ConfigDict(extra="forbid")

    optional: list[NonEmpty] = Field(default_factory=list)
    required: list[NonEmpty] = Field(default_factory=list)
    # Headings that open the requirements, close them (perks, nice to have), and name duties or the company.
    required_headings: list[NonEmpty] = Field(default_factory=list)
    closing_headings: list[NonEmpty] = Field(default_factory=list)
    duties_headings: list[NonEmpty] = Field(default_factory=list)
    about_headings: list[NonEmpty] = Field(default_factory=list)
    # What opens a list of examples ("ad esempio"), and words that address the candidate ("hai").
    examples: list[NonEmpty] = Field(default_factory=list)
    candidate_cues: list[NonEmpty] = Field(default_factory=list)
    # Negators that cancel what follows them ("escluso"), and those that cancel only the next word, past an
    # article ("senza esperienza", "nessuna quota").
    negations: list[NonEmpty] = Field(default_factory=list)
    next_word_negations: list[NonEmpty] = Field(default_factory=list)
    articles: list[NonEmpty] = Field(default_factory=list)
    # A title word that names a developer role.
    title_roles: list[NonEmpty] = Field(default_factory=list)


class LanguageWords(BaseModel):
    """The words extraction reads spoken languages by, matched literally."""

    model_config = ConfigDict(extra="forbid")

    # Language code -> the names the pack's language gives it ("en": ["inglese"]).
    names: dict[str, list[NonEmpty]] = Field(default_factory=dict)
    # Level words, each at the lowest level it spans ("fluente": C1); C2 is native wording.
    levels: dict[CefrLevel, list[NonEmpty]] = Field(default_factory=dict)
    proficiency: list[NonEmpty] = Field(default_factory=list)
    headings: list[NonEmpty] = Field(default_factory=list)
    # What splits a sentence into two claims ("ma").
    contrast: list[NonEmpty] = Field(default_factory=list)

    @model_validator(mode="after")
    def _names_known_languages(self) -> "LanguageWords":
        unknown = sorted(set(self.names) - set(LANGUAGES))
        if unknown:
            raise ValueError(f"language_words names a language wwft does not know: {', '.join(unknown)}")
        return self


class ProfileWords(BaseModel):
    """The words extraction reads level and experience by, matched literally."""

    model_config = ConfigDict(extra="forbid")

    # Title words that state a level; title role words and ad wording that only suggest one.
    levels: dict[Seniority, list[NonEmpty]] = Field(default_factory=dict)
    roles: dict[Seniority, list[NonEmpty]] = Field(default_factory=dict)
    evidence: dict[Seniority, list[NonEmpty]] = Field(default_factory=dict)
    # Duty wording, read only in the duties and requirements parts ("coordinando una squadra di").
    duties: dict[Seniority, list[NonEmpty]] = Field(default_factory=dict)
    # Reporting phrases and prepositions before a boss's level, not the job's ("a riporto di", "alla").
    reporting: list[NonEmpty] = Field(default_factory=list)
    # What comes up to two words before an entry phrase when first-timers are only welcome too ("anche").
    welcome_too: list[NonEmpty] = Field(default_factory=list)
    # Title phrases holding a level word that names no level ("quadro elettrico"), and assistant nouns: an
    # assistant's title states no level.
    not_levels: list[NonEmpty] = Field(default_factory=list)
    assistants: list[NonEmpty] = Field(default_factory=list)
    level_labels: list[NonEmpty] = Field(default_factory=list)
    years: list[NonEmpty] = Field(default_factory=list)
    experience: list[NonEmpty] = Field(default_factory=list)
    # "over" before a number of years, and wording about the company's own history: neither asks experience.
    company_age: list[NonEmpty] = Field(default_factory=list)
    company_history: list[NonEmpty] = Field(default_factory=list)


class ContractWords(BaseModel):
    """The words extraction reads contract type, working time and a conversion prospect by, matched literally.

    One list per contract type, named as its value; internship reads `profile_words.levels.intern`.
    """

    model_config = ConfigDict(extra="forbid")

    permanent: list[NonEmpty] = Field(default_factory=list)
    fixed_term: list[NonEmpty] = Field(default_factory=list)
    apprenticeship: list[NonEmpty] = Field(default_factory=list)
    agency_temp: list[NonEmpty] = Field(default_factory=list)
    # Agency work whose term the words state ("somministrazione a tempo determinato", "staff leasing").
    agency_fixed: list[NonEmpty] = Field(default_factory=list)
    agency_open_ended: list[NonEmpty] = Field(default_factory=list)
    freelance_vat: list[NonEmpty] = Field(default_factory=list)
    collaboration: list[NonEmpty] = Field(default_factory=list)
    on_call: list[NonEmpty] = Field(default_factory=list)
    seasonal: list[NonEmpty] = Field(default_factory=list)
    # Employment with no term stated ("RAL", "assunzione diretta").
    employee: list[NonEmpty] = Field(default_factory=list)
    # What joins two contract types an ad offers ("o").
    alternatives: list[NonEmpty] = Field(default_factory=list)
    full_time: list[NonEmpty] = Field(default_factory=list)
    part_time: list[NonEmpty] = Field(default_factory=list)
    # What follows a number of weekly hours ("ore settimanali").
    weekly_hours: list[NonEmpty] = Field(default_factory=list)
    # A later move to a longer or direct contract ("finalità assuntiva"); the contract words after it are not
    # the one offered now.
    conversion: list[NonEmpty] = Field(default_factory=list)


class ResumeWords(BaseModel):
    """The words the resume prefill reads, matched literally."""

    model_config = ConfigDict(extra="forbid")

    location_labels: list[NonEmpty] = Field(default_factory=list)
    remote: list[NonEmpty] = Field(default_factory=list)


class SalaryConvention(BaseModel):
    currency: Currency
    period: SalaryPeriod
    basis: Literal["gross", "net"]
    term: str | None = None


class MarketPack(BaseModel):
    id: str = Field(pattern=NAME_PATTERN.pattern)
    version: int = Field(ge=1)
    name: str
    country: str = Field(pattern=r"^[A-Z]{2}$")
    # The country's own names, accepted in a location next to its places ("Milano, Italia").
    country_names: list[str] = Field(default_factory=list)
    locales: list[str]
    role_families: list[RoleFamily]
    companies: list[Company] = Field(default_factory=list)
    legal_suffixes: list[str] = Field(default_factory=list)
    agency_phrases: list[str] = Field(default_factory=list)
    # An agency hiring for itself ("entra nel nostro team"): with no client cue, the agency is the employer.
    own_hiring_phrases: list[NonEmpty] = Field(default_factory=list)
    agency_names: list[str] = Field(default_factory=list)
    # Words in a company name that make it an agency ("agenzia per il lavoro").
    agency_name_words: list[NonEmpty] = Field(default_factory=list)
    # After an agency's name: a branch ("filiale") or words that name no other company ("gruppo").
    branch_words: list[NonEmpty] = Field(default_factory=list)
    generic_name_words: list[NonEmpty] = Field(default_factory=list)
    agency_words: AgencyWords = Field(default_factory=AgencyWords)
    reserved_words: ReservedWords = Field(default_factory=ReservedWords)
    practical_words: PracticalWords = Field(default_factory=PracticalWords)
    compliance_words: ComplianceWords = Field(default_factory=ComplianceWords)
    # A post that is an open application, not a specific vacancy: anywhere ("candidatura spontanea"), or only
    # in the title, where footers use the words too ("talent pool").
    evergreen_phrases: list[NonEmpty] = Field(default_factory=list)
    evergreen_title_phrases: list[NonEmpty] = Field(default_factory=list)
    page_words: PageWords = Field(default_factory=PageWords)
    work_mode_phrases: WorkModePhrases = Field(default_factory=WorkModePhrases)
    # A sentence offering a home or remote option, an office one and a hybrid one, joined by
    # contract_words.alternatives ("da casa, in ufficio o ibrido"), reads remote.
    home_words: list[NonEmpty] = Field(default_factory=list)
    office_words: list[NonEmpty] = Field(default_factory=list)
    # Single words a source's "any of these words" search finds remote ads with (remoto, telelavoro).
    remote_search_words: list[NonEmpty] = Field(default_factory=list)
    places: list[Place] = Field(default_factory=list)
    salary: SalaryConvention | None = None
    pay_words: PayWords = Field(default_factory=PayWords)
    requirement_words: RequirementWords = Field(default_factory=RequirementWords)
    language_words: LanguageWords = Field(default_factory=LanguageWords)
    profile_words: ProfileWords = Field(default_factory=ProfileWords)
    contract_words: ContractWords = Field(default_factory=ContractWords)
    # A renewal ("rinnovo") is a conversion when permanent wording follows it in its clause, unless negated.
    renewal_words: list[NonEmpty] = Field(default_factory=list)
    resume_words: ResumeWords = Field(default_factory=ResumeWords)
    # Words that make a number of years an age, not experience (età).
    age_words: list[NonEmpty] = Field(default_factory=list)
    places_source: str | None = None
    municipalities: list[Municipality] = Field(default_factory=list)
    provinces: dict[str, Province] = Field(default_factory=dict)  # by code
    municipalities_source: str | None = None
    areas: list[Area] = Field(default_factory=list)
    area_phrases: AreaPhrases = Field(default_factory=AreaPhrases)
    # Gender forms a job title carries ("Sviluppatore/a", "(m/f)"), dropped before titles are compared.
    title_gender_forms: list[NonEmpty] = Field(default_factory=list)
    # Titles too common to call a close title a possible duplicate ("Magazziniere").
    generic_titles: list[NonEmpty] = Field(default_factory=list)
    # More names for core's countries and hiring regions (country code or region id -> names).
    region_names: dict[str, list[NonEmpty]] = Field(default_factory=dict)
    # Languages an onsite or hybrid job here likely needs when its ad states none (it).
    implied_languages: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _names_known_places(self) -> "MarketPack":
        unknown = sorted(set(self.region_names) - place_keys())
        if unknown:
            raise ValueError(f"region_names names no country or region wwft knows: {', '.join(unknown)}")
        return self

    @model_validator(mode="after")
    def _implies_known_languages(self) -> "MarketPack":
        unknown = sorted(set(self.implied_languages) - set(LANGUAGES))
        if unknown:
            raise ValueError(f"implied_languages names a language wwft does not know: {', '.join(unknown)}")
        return self

    @model_validator(mode="after")
    def _capitals_are_municipalities(self) -> "MarketPack":
        municipalities = {(m.name, m.province) for m in self.municipalities}
        missing = sorted(
            code
            for code, p in self.provinces.items()
            if any((capital, code) not in municipalities for capital in p.capitals)
        )
        if missing:
            raise ValueError(f"provinces whose capital is not among the municipalities: {', '.join(missing)}")
        return self


def _union_key(item: object) -> object:
    return item.model_dump_json() if isinstance(item, BaseModel) else item


def _union[T](base: list[T], extra: list[T]) -> list[T]:
    known = {_union_key(item) for item in base}
    return base + [item for item in extra if _union_key(item) not in known]


def _union_map[K, T](base: dict[K, list[T]], extra: dict[K, list[T]]) -> dict[K, list[T]]:
    return {key: _union(base.get(key, []), extra.get(key, [])) for key in base | extra}


def union_words[W: BaseModel](base: W, *extra: W) -> W:
    """Every list of word models joined, and every list in their maps."""
    for more in extra:
        update: dict[str, Any] = {}
        for name in type(base).model_fields:
            mine, theirs = getattr(base, name), getattr(more, name)
            update[name] = _union_map(mine, theirs) if isinstance(mine, dict) else _union(mine, theirs)
        base = base.model_copy(update=update)
    return base


def boards(base: list[Company], extra: list[Company]) -> list[Company]:
    """One entry per board: a plugin listing a seeded company again adds nothing."""
    known = {(company.ats, company.slug) for company in base}
    return base + [company for company in extra if (company.ats, company.slug) not in known]


def _merge(base: MarketPack, extra: MarketPack) -> MarketPack:
    families = {family.id: family.model_copy(deep=True) for family in base.role_families}
    for family in extra.role_families:
        if family.id not in families:
            families[family.id] = family
            continue
        synonyms = families[family.id].synonyms
        for locale, words in family.synonyms.items():
            known = synonyms.setdefault(locale, [])
            known.extend(word for word in words if word not in known)
        keywords = families[family.id].keywords
        keywords.extend(word for word in family.keywords if word not in keywords)
    lists = (
        "country_names", "locales", "legal_suffixes", "agency_phrases", "agency_names", "places",
        "remote_search_words", "age_words", "agency_name_words", "branch_words", "generic_name_words",
        "municipalities", "areas", "title_gender_forms", "generic_titles", "evergreen_phrases",
        "evergreen_title_phrases", "implied_languages", "own_hiring_phrases", "home_words", "office_words",
        "renewal_words",
    )  # fmt: skip
    word_models = (
        "work_mode_phrases", "pay_words", "requirement_words", "language_words", "profile_words",
        "contract_words", "resume_words", "agency_words", "reserved_words", "practical_words",
        "compliance_words", "page_words",
        "area_phrases",
    )  # fmt: skip
    update: dict[str, Any] = {name: _union(getattr(base, name), getattr(extra, name)) for name in lists}
    update |= {name: union_words(getattr(base, name), getattr(extra, name)) for name in word_models}
    update |= {
        "role_families": list(families.values()),
        "provinces": extra.provinces | base.provinces,
        "companies": boards(base.companies, extra.companies),
        "region_names": _union_map(base.region_names, extra.region_names),
    }
    return base.model_copy(update=update)


def registrations(group: str, name: str | None = None) -> list[tuple[Distribution, EntryPoint]]:
    """Each entry point of a group, of one id or all, with the distribution that registers it."""
    return [
        (dist, entry)
        for dist in distributions()
        for entry in dist.entry_points.select(group=group)
        if name in (None, entry.name)
    ]


def api_problem(dist: Distribution, market: str) -> str | None:
    """Why a package's declared market API range rules it out, read from metadata alone; None if it fits."""
    declared = next((entry.value for entry in dist.entry_points.select(group=API_GROUP, name=market)), "")
    try:
        needed = SpecifierSet(declared)
    except InvalidSpecifier:
        needed = None
    if not declared or needed is None:
        message = "market pack {pack} declares no valid market API range; update the pack"
        return t("pack.no_api", message, pack=dist.name)
    if needed.contains(MARKET_API):
        return None
    floors = (s.version for s in needed if s.operator in (">=", ">", "~=", "==") and "*" not in s.version)
    what = "wwft" if any(Version(floor) > Version(MARKET_API) for floor in floors) else "the pack"
    message = "market pack {pack} needs market API {needed}, wwft has {api}; update {what}"
    return t("pack.api_mismatch", message, pack=dist.name, needed=declared, api=MARKET_API, what=what)


def load_pack(market: str) -> MarketPack:
    pack: MarketPack | None = None
    found = registrations(GROUP, market)
    problem = next(filter(None, (api_problem(dist, market) for dist, _ in found)), None)
    if problem:
        raise PackError(problem)
    for _, entry in found:
        try:
            contributed = MarketPack.model_validate(entry.load()())
        except (ImportError, AttributeError, TypeError) as exc:  # the plugin's code fails to load or run
            reason = f"{type(exc).__name__}: {exc}"
            raise PackError(
                t(
                    "pack.unloadable",
                    "market pack {pack} does not load: {reason}",
                    pack=entry.value,
                    reason=reason,
                )
            ) from exc
        except ValidationError as exc:
            reason = exc.errors()[0]["msg"]
            raise PackError(
                t("pack.invalid", "market pack {pack} is invalid: {reason}", pack=entry.value, reason=reason)
            ) from exc
        if contributed.id != market:
            raise PackError(
                f"entry point {entry.value} registered as {market!r} returns pack {contributed.id!r}"
            )
        pack = contributed if pack is None else _merge(pack, contributed)
    if pack is None:
        installed = installed_ids()
        missing = f"no market pack {market!r} is installed; installed: {', '.join(installed)}"
        raise PackError(missing if installed else none_installed())
    return _with_esco(pack)


def esco_build_path(pack_id: str) -> Path:
    return resolve_paths().data_dir / "packs" / f"{pack_id}.esco.json"


def esco_build(pack_id: str) -> dict[str, Any] | None:
    path = esco_build_path(pack_id)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _with_esco(pack: MarketPack) -> MarketPack:
    """Add the locally built ESCO occupation labels to each family's synonyms, if a build exists."""
    built = esco_build(pack.id)
    if not built:
        return pack
    families = []
    for family in pack.role_families:
        synonyms = {locale: list(words) for locale, words in family.synonyms.items()}
        for locale, labels in built["families"].get(family.id, {}).items():
            known = synonyms.setdefault(locale, [])
            known.extend(label for label in labels if label not in known)
        families.append(family.model_copy(update={"synonyms": synonyms}))
    return pack.model_copy(update={"role_families": families})


def load_packs(markets: list[str]) -> list[MarketPack]:
    packs = [load_pack(market) for market in markets]
    try:
        hiring_places((pack.region_names for pack in packs), {})
    except ValueError as exc:  # a name two places share would silently overwrite the other
        raise PackError(
            t("pack.invalid_names", "market packs name places inconsistently: {reason}", reason=exc)
        ) from exc
    return packs


def none_installed() -> str:
    return t("pack.none_installed", "no market installed: wwft market add it")


def installed_ids() -> list[str]:
    return sorted({entry.name for _, entry in registrations(GROUP)})


def installed_packs() -> list[MarketPack]:
    """Every installed pack but those whose market API range rules them out: they stay off, never imported."""
    off = {entry.name for dist, entry in registrations(GROUP) if api_problem(dist, entry.name)}
    return load_packs([market for market in installed_ids() if market not in off])


def location_parts(location: str) -> list[str]:
    """Milano (MI), Lombardia -> [milano, lombardia]: comma, slash or " - " parts, without parentheses."""
    parts = re.split(r"[,/]|\s-\s", re.sub(r"\(.*?\)", " ", location))
    return [normalize(part) for part in parts if part.strip()]


def _place(name: str, pack: MarketPack) -> Place | None:
    wanted = normalize(name)
    return next((p for p in pack.places if wanted in {normalize(n) for n in p.names()}), None)


def place_parts(location: str, packs: list[MarketPack]) -> list[str] | None:
    """The parts of a location that are not country names; None for a blank one."""
    country = {normalize(name) for pack in packs for name in pack.country_names}
    parts = location_parts(location)
    return [part for part in parts if part not in country] if parts else None


def _places(location: str, pack: MarketPack) -> list[Place] | None:
    """The places a location names once country names are dropped; None unless every part resolves."""
    parts = place_parts(location, [pack])
    places = [_place(part, pack) for part in parts or []]
    return None if parts is None or None in places else [place for place in places if place]


def _resolved(location: str, packs: list[MarketPack]) -> list[tuple[MarketPack, Place]] | None:
    found = ((pack, _places(location, pack)) for pack in packs)
    return next(([(pack, place) for place in places] for pack, places in found if places), None)


def markets_for(locations: list[str], packs: list[MarketPack]) -> dict[str, list[str]]:
    """Pack id -> the locations that are wholly its places ("Venice, CA" is not Venezia)."""
    found = {pack.id: [where for where in locations if _places(where, pack) is not None] for pack in packs}
    return {market: matched for market, matched in found.items() if matched}


def wanted_locations(locations: list[str], packs: list[MarketPack]) -> list[str]:
    """The non-blank locations; none at all when one of them is just a country (the whole market)."""
    parts = {where: rest for where in locations if (rest := place_parts(where, packs)) is not None}
    return list(parts) if all(parts.values()) else []


def place_names(location: str, packs: list[MarketPack]) -> set[str]:
    """Names of the places a location names, a region's places too; the location if not wholly places."""
    resolved = _resolved(location, packs)
    if resolved is None:
        return {normalize(location)}
    covered = [
        p for pack, place in resolved for p in [place, *(q for q in pack.places if q.region == place.name)]
    ]
    return {normalize(name) for place in covered for name in place.names()}


def pack_place_name(location: str, packs: list[MarketPack]) -> list[str]:
    """The names of the places as their pack spells them (Milan -> Milano), or the location as given."""
    resolved = _resolved(location, packs)
    return [place.name for _, place in resolved] if resolved else [location]


def all_families(packs: list[MarketPack]) -> list[RoleFamily]:
    """Role families across markets; the first market's definition of an id wins."""
    seen: dict[str, RoleFamily] = {}
    for pack in packs:
        for family in pack.role_families:
            seen.setdefault(family.id, family)
    return list(seen.values())


def family_hits(text: str, families: list[RoleFamily]) -> list[tuple[int, str, str]]:
    """(occurrences, family id, first synonym found) for each family named in text, most named first."""
    haystack = normalize(text)
    hits = []
    for family in families:
        found = family.pattern.findall(haystack)
        if found:
            hits.append((len(found), family.id, found[0]))
    return sorted(hits, key=lambda hit: -hit[0])


def with_subfamilies(selected: list[str], families: list[RoleFamily]) -> set[str]:
    """Choosing a group (it) means all its subfamilies too."""
    return set(selected) | {family.id for family in families if family.group in selected}


def groups_of(ids: set[str], families: list[RoleFamily]) -> set[str]:
    return {family.group for family in families if family.id in ids and family.group}
