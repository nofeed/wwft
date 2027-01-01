"""What ML1 extracts from a listing: each value with the exact words it comes from; no quote, no value."""

from typing import Literal

from pydantic import BaseModel, Field

from wwft.packs import PaymentsPerYear, SalaryPeriod, Seniority

Requirement = Literal["required", "desirable", "example", "unknown"]
ContractType = Literal[
    "permanent", "fixed_term", "apprenticeship", "agency_temp", "internship", "freelance_vat",
    "collaboration", "on_call", "seasonal", "employee",
]  # fmt: skip
PayBasis = Literal["employee_gross", "employee_net", "freelance_fee", "day_rate", "hourly", "stipend"]
WorkingTime = Literal["full_time", "part_time"]
ReservedCategory = Literal["l68", "l68_art1", "l68_art18", "open_also", "none"]
CcnlCategory = Literal["operaio", "impiegato", "quadro", "dirigente"]
Practical = Literal["driving_licence", "own_car", "shifts", "nights_weekends", "travel", "on_call_duty"]
AgencySignal = Literal[
    "somministrazione", "ricerca_selezione", "direct_hire", "staff_leasing", "authorisation_line"
]  # fmt: skip
Compliance = Literal["age_limit", "appearance", "photo", "current_salary", "asks_candidate_to_pay"]
AdLanguage = Literal["IT", "EN", "DE", "FR", "ES", "PT", "NL"]


class Quoted(BaseModel):
    quote: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)


class Stated[T](Quoted):
    value: T


class Salary(Quoted):
    min: float | None = None
    max: float | None = None
    currency: str | None = None
    period: SalaryPeriod | None = None
    ral: bool = False
    pay_basis: PayBasis | None = None
    pay_basis_assumed: bool = False  # an unstated basis taken from the market's convention
    payments_per_year: Stated[PaymentsPerYear] | None = None
    part_time_pay: Quoted | None = None  # wording that makes a part-time ad's RAL its actual pay
    includes_variable: bool = False  # a target or OTE figure, not the fixed base
    doubtful: bool = False  # implausible figure, or a unit the ad does not state
    field_disagrees: str | None = None  # the source's pay field, when the ad's own words say otherwise


class Contract(Stated[ContractType]):
    agency_term: Literal["fixed", "open_ended"] | None = None  # agency_temp only


class Inferred(BaseModel):
    value: Seniority
    quotes: list[str] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)


class Skill(Quoted):
    id: str
    name: str
    requirement: Requirement


class SpokenLanguage(Quoted):
    language: str
    level: str | None = None  # CEFR code only; native wording is C2
    required: Literal["required", "optional", "unknown"]


class Extraction(BaseModel):
    """A field the listing does not state with confidence is None (or an empty list): never a guess."""

    salary: Salary | None = None
    target_pay: Salary | None = None  # beside a fixed salary; never compared with a floor
    seniority_stated: Stated[Seniority] | None = None
    seniority_inferred: Inferred | None = None
    min_experience_years: Stated[int] | None = None
    ad_language: Stated[AdLanguage] | None = None
    contract_type: list[Contract] = Field(default_factory=list)
    working_time: Stated[WorkingTime] | None = None
    hours_per_week: Stated[float] | None = None
    conversion_prospect: Stated[bool] | None = None
    reserved_category: Stated[ReservedCategory] | None = None
    evergreen: Stated[bool] | None = None
    ccnl: Stated[str] | None = None
    ccnl_level: Stated[str] | None = None
    ccnl_category: Stated[CcnlCategory] | None = None
    practical: list[Stated[Practical]] = Field(default_factory=list)
    certificates: list[Stated[str]] = Field(default_factory=list)
    agency_signals: list[Stated[AgencySignal]] = Field(default_factory=list)
    employer: Stated[str] | None = None
    agency_name: Stated[str] | None = None
    skills: list[Skill] = Field(default_factory=list)
    spoken_languages: list[SpokenLanguage] = Field(default_factory=list)
    primary_stack: list[Skill] = Field(default_factory=list)  # required stack skills of a tech role
    region_restriction: Stated[str] | None = None
    residence: list[Stated[str]] = Field(default_factory=list)  # where the ad says you must live
    compliance: list[Stated[Compliance]] = Field(default_factory=list)  # flags only (finding 19)

    def quotes(self) -> list[str]:
        """Every quote the extraction rests on; each is an exact substring of the listing text."""
        single: list[Quoted | None] = [self.salary, self.target_pay, self.seniority_stated]
        single += [self.min_experience_years, self.salary and self.salary.payments_per_year]
        single += [self.salary and self.salary.part_time_pay]
        single += [self.ad_language, self.employer, self.agency_name, self.region_restriction]
        single += [self.working_time, self.hours_per_week, self.conversion_prospect, self.reserved_category]
        single += [self.evergreen, self.ccnl, self.ccnl_level, self.ccnl_category]
        found = [item.quote for item in single if item]
        found += [self.salary.field_disagrees] if self.salary and self.salary.field_disagrees else []
        found += self.seniority_inferred.quotes if self.seniority_inferred else []
        many: list[Quoted] = [*self.contract_type, *self.skills, *self.spoken_languages, *self.practical]
        many += [*self.certificates, *self.agency_signals, *self.compliance, *self.residence]
        return found + [item.quote for item in many]
