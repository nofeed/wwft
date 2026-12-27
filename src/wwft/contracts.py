"""Models and codes every lane shares. A new reason code is added to ReasonCode by PR, nowhere else."""

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field

from wwft.messages import t
from wwft.settings import Remote, ShownVerification


class ReasonCode(StrEnum):
    """Why a job is set aside or flagged; a search Message for it has the code `job.<value>`."""

    # Set aside, with the lane that produces the code. Under R2 a code here is also emitted as a flag when the
    # value behind it is not measured, or the pay figure was annualised or pro-rated.
    DEAL_BREAKER = "deal_breaker"  # later
    EXCLUDED_ROLE_FAMILY = "excluded_role_family"  # F
    EXCLUDED_STACK = "excluded_stack"  # F
    BELOW_MATCH_THRESHOLD = "below_match_threshold"  # G
    REGION_RESTRICTED = "region_restricted"  # 1b
    REMOTE_NAMED_COUNTRY = "remote_named_country"  # a flag when only the ad's wording names the country
    NOT_ELIGIBLE = "not_eligible"  # later
    REQUIRED_LANGUAGE = "required_language"  # F
    AD_LANGUAGE = "ad_language"  # F: only the explicit "hide this language" override
    # F: a flag when the figure was annualised or pro-rated, read through part-time pay wording, or compared
    # with part_time_floor
    BELOW_SALARY_FLOOR = "below_salary_floor"
    BELOW_DAY_RATE_FLOOR = "below_day_rate_floor"  # F
    EXCLUDED_SENIORITY = "excluded_seniority"  # F: a flag on an unmeasured level
    EXCLUDED_CONTRACT_TYPE = "excluded_contract_type"  # F: a flag on an unmeasured contract value
    BLACKLISTED = "blacklisted"  # C
    ALREADY_APPLIED = "already_applied"  # C
    ALREADY_REJECTED = "already_rejected"  # C
    DUPLICATE = "duplicate"  # C
    PROBABLY_CLOSED = "probably_closed"  # E
    CLOSED = "closed"  # E
    BELOW_MIN_VERIFICATION = "below_min_verification"  # E
    RESERVED_CATEGORY = "reserved_category"  # F: only when the profile says no
    EVERGREEN = "evergreen"  # F: with filters.hide_evergreen on; else a flag
    # Set aside by the core search before the lanes land.
    NO_QUERY_MATCH = "no_query_match"
    OTHER_FAMILY = "other_family"
    NEEDS_STACK = "needs_stack"
    WORK_MODE = "work_mode"
    OUTSIDE_LOCATIONS = "outside_locations"
    TOO_OLD = "too_old"
    # Flags: shown with the job, never set aside.
    AD_LANGUAGE_FOREIGN = "ad_language_foreign"  # F
    REQUIRED_LANGUAGE_UNKNOWN = "required_language_unknown"  # F
    WHITELISTED = "whitelisted"  # C: flag; soft filters and ranking respect it, hard filters do not
    POSSIBLE_DUPLICATE = "possible_duplicate"  # C: a close title of an application with no company
    POSSIBLE_DUPLICATE_AGENCY = "possible_duplicate_agency"  # C, E: a close title at the posting agency
    SOURCES_DISAGREE = "sources_disagree"
    REGION_UNRECOGNISED = "region_unrecognised"
    TIMEZONE_OVERLAP_LOW = "timezone_overlap_low"
    HYBRID_OPTION = "hybrid_option"
    OFFICE_OPTION = "office_option"
    FAMILY_UNCLEAR = "family_unclear"
    WORK_MODE_UNKNOWN = "work_mode_unknown"
    LOCATION_UNKNOWN = "location_unknown"
    AD_TEXT_UNAVAILABLE = "ad_text_unavailable"  # F
    PAY_NOT_COMPARED = "pay_not_compared"  # F: net, hourly without hours, monthly without payments, no basis
    BELOW_FLOOR_AT_ENTRY = "below_floor_at_entry"  # F: the lower end is below the floor, the upper is not
    RESERVED_CATEGORY_UNKNOWN = "reserved_category_unknown"  # F
    ITALIAN_LIKELY_REQUIRED = "italian_likely_required"  # F
    MAY_NOT_COMPLY = "may_not_comply"  # F
    ASKS_CANDIDATE_TO_PAY = "asks_candidate_to_pay"  # F
    APPLIED_SAME_ROLE_ELSEWHERE = "applied_same_role_elsewhere"  # C
    REJECTED_BEFORE = "rejected_before"  # C: after already_rejected expires
    PRACTICAL_REQUIREMENT = "practical_requirement"  # F: a driving licence, shifts, a certificate (T15)


SET_ASIDE_CODES = frozenset({
    ReasonCode.DEAL_BREAKER, ReasonCode.EXCLUDED_ROLE_FAMILY,
    ReasonCode.EXCLUDED_STACK, ReasonCode.BELOW_MATCH_THRESHOLD, ReasonCode.REGION_RESTRICTED,
    ReasonCode.REMOTE_NAMED_COUNTRY, ReasonCode.NOT_ELIGIBLE, ReasonCode.REQUIRED_LANGUAGE,
    ReasonCode.AD_LANGUAGE,
    ReasonCode.BELOW_SALARY_FLOOR, ReasonCode.BELOW_DAY_RATE_FLOOR, ReasonCode.EXCLUDED_SENIORITY,
    ReasonCode.EXCLUDED_CONTRACT_TYPE, ReasonCode.BLACKLISTED, ReasonCode.ALREADY_APPLIED,
    ReasonCode.ALREADY_REJECTED, ReasonCode.DUPLICATE, ReasonCode.PROBABLY_CLOSED, ReasonCode.CLOSED,
    ReasonCode.BELOW_MIN_VERIFICATION, ReasonCode.RESERVED_CATEGORY, ReasonCode.EVERGREEN,
    ReasonCode.NO_QUERY_MATCH, ReasonCode.OTHER_FAMILY, ReasonCode.NEEDS_STACK, ReasonCode.WORK_MODE,
    ReasonCode.OUTSIDE_LOCATIONS, ReasonCode.TOO_OLD,
})  # fmt: skip


def _set_aside_code(code: ReasonCode) -> ReasonCode:
    if code not in SET_ASIDE_CODES:
        raise ValueError(
            t(
                "contracts.flag_code",
                "{reason} is a flag, never a reason a job is set aside",
                reason=code.value,
            )
        )
    return code


SetAsideCode = Annotated[ReasonCode, AfterValidator(_set_aside_code)]


class SetAside(BaseModel):
    code: SetAsideCode
    explanation: str
    evidence: str | None = None


class SearchFilters(BaseModel):
    # Saved searches store this as JSON, so new fields need defaults.
    query: str = ""
    role_families: list[str] | None = None
    locations: list[str] | None = None
    remote: Remote | None = None
    salary_min: int | None = Field(default=None, gt=0)
    currency: str = "EUR"
    posted_within_days: int | None = Field(default=None, ge=1)
    sources: list[str] | None = None
    min_verification: ShownVerification | None = None  # default: the min_verification setting
    profile: str | None = None  # the profile layer to search under; default: the active one
    min_match: int | None = Field(default=None, ge=0, le=100)  # lower scores are set aside
    sort: Literal["match", "date"] = "match"
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = None


class SourceLink(BaseModel):
    name: str
    url: str


class ResultRow(BaseModel):
    """One result. Fields a lane has not filled stay unset and are left out of the output."""

    id: int
    title: str
    company: str | None
    location: str | None
    remote: str
    work_mode_evidence: list[str] | None
    salary: str | None
    date: str  # the job's earliest date, labelled for what it is
    sources: list[SourceLink]
    flags: list[str]
    score: int | None = None
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    employer_confidence: str | None = None  # E
    verification_category: str | None = None  # E
    verification_method: str | None = None  # E
    verification_explanation: str | None = None  # E
    set_aside: list[SetAside] = Field(default_factory=list)  # F, C, G
    already_applied: str | None = None  # C: "already applied on 3 Nov via Adzuna"
    country: str | None = None  # H: the job's country code, so merged markets show where each job is
    fetched: str | None = None  # "3 Nov": when a job from a source not fetched in this search was last seen

    def output(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_unset=True)
