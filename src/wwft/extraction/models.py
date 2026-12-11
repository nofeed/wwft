"""What ML1 extracts from a listing: each value with the exact words it comes from; no quote, no value."""

from typing import Literal

from pydantic import BaseModel, Field

from wwft.packs import SalaryPeriod

Requirement = Literal["required", "desirable", "example", "unknown"]
Seniority = Literal["intern", "junior", "mid", "senior", "lead"]
ContractType = Literal["permanent", "fixed-term", "b2b", "freelance", "internship"]
AdLanguage = Literal["IT", "EN", "DE", "FR", "ES", "PT", "NL"]


class Quoted(BaseModel):
    quote: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)


class Salary(Quoted):
    min: float | None = None
    max: float | None = None
    currency: str | None = None
    period: SalaryPeriod | None = None
    gross_net: Literal["gross", "net"] | None = None
    ral: bool = False
    doubtful: bool = False  # implausible figure, or a unit the ad does not state


class Stated[T](Quoted):
    value: T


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
    seniority_stated: Stated[Seniority] | None = None
    seniority_inferred: Inferred | None = None
    min_experience_years: Stated[int] | None = None
    ad_language: Stated[AdLanguage] | None = None
    contract_type: Stated[ContractType] | None = None
    employer: Stated[str] | None = None
    agency_name: Stated[str] | None = None
    skills: list[Skill] = Field(default_factory=list)
    spoken_languages: list[SpokenLanguage] = Field(default_factory=list)
    primary_stack: list[Skill] = Field(default_factory=list)  # required stack skills of a tech role
    region_restriction: Stated[str] | None = None

    def quotes(self) -> list[str]:
        """Every quote the extraction rests on; each is an exact substring of the listing text."""
        single: list[Quoted | None] = [self.salary, self.seniority_stated, self.min_experience_years]
        single += [self.ad_language, self.contract_type, self.employer, self.agency_name]
        single.append(self.region_restriction)
        found = [item.quote for item in single if item]
        found += self.seniority_inferred.quotes if self.seniority_inferred else []
        return found + [item.quote for item in (*self.skills, *self.spoken_languages)]
