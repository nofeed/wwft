"""Lane F's hard filters on extracted values: pay floors, contract type, seniority, spoken languages, stack.

Only measured fields set a job aside (R2, B5); on a value the labelled set does not measure yet, a filter
flags instead.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from wwft import pay, rank
from wwft.contracts import SearchFilters
from wwft.messages import Message, t
from wwft.settings import current
from wwft.skills import display

Check = Callable[[dict[str, Any], list[Message]], Message | None]

# Values the labelled set measures (pass bar 11 for contracts, T10 for levels);
# tests/test_extraction_labelled.py fails when these differ from the report's measured values.
MEASURED_CONTRACT_TYPES = frozenset(
    {"fixed_term", "apprenticeship", "internship", "freelance_vat", "seasonal", "employee"}
)
MEASURED_SENIORITY = frozenset({"intern", "entry", "junior", "senior", "lead", "director", "executive"})


@dataclass(frozen=True)
class Rules:
    floors: pay.Floors
    excluded_seniority: frozenset[str]
    excluded_contract_types: frozenset[str]
    excluded_stack: frozenset[str]
    excluded_families: list[str]
    spoken: dict[str, str] | None  # language -> CEFR level or native; None is unknown
    hidden_ad_languages: frozenset[str]
    hide_evergreen: bool

    @classmethod
    def load(cls, conn: sqlite3.Connection, filters: SearchFilters) -> "Rules":
        salary = (
            None
            if filters.salary_min is None
            else {"amount": filters.salary_min, "currency": filters.currency}
        )
        floors = pay.Floors(
            salary,
            current(conn, "part_time_floor"),
            current(conn, "day_rate_floor"),
            current(conn, "salary.floor_tolerance_pct"),
            current(conn, "salary.assume_gross_annual"),
            current(conn, "currency.rates"),
        )
        spoken = current(conn, "spoken_languages")
        return cls(
            floors,
            frozenset(current(conn, "excluded_seniority")),
            frozenset(current(conn, "excluded_contract_type")),
            frozenset(current(conn, "excluded_primary_stack")),
            current(conn, "excluded_families"),
            None if spoken is None else {item["language"]: item["level"] for item in spoken},
            frozenset(current(conn, "filters.hide_ad_languages")),
            current(conn, "filters.hide_evergreen"),
        )

    def checks(self) -> tuple[Check, ...]:
        return (
            self.stack, self.pay, self.contract, self.seniority, self.hidden_language, self.languages,
            self.evergreen,
        )  # fmt: skip

    def stack(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        """Set aside a tech role whose whole primary stack you excluded (B6)."""
        needed = main_stack(job)
        if not needed or not needed <= self.excluded_stack:
            return None
        return Message.of("job.excluded_stack", "main stack {stack}, which you excluded", stack=named(needed))

    def pay(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        # Pay with no ad text around it has no stated unit: shown raw, never compared.
        if not job["description"]:
            return None
        extraction = job["extraction"]
        found = pay.compare(extraction, self.floors)
        quote = extraction.salary and extraction.salary.quote
        if isinstance(found, pay.NotCompared):
            message = "pay not compared with your floor: {why}"
            flags.append(Message.of("job.pay_not_compared", message, quote, why=found.why))
            return None
        if found is None:
            return None
        how = f" ({'; '.join(found.notes)})" if found.notes else ""
        if found.below_top and found.day_rate:
            below = Message.of("job.below_day_rate_floor", "below your day rate floor{how}", quote, how=how)
            return measured_or_flag(below, not found.derived, flags)
        if found.below_top:
            below = Message.of("job.below_salary_floor", "below your salary floor{how}", quote, how=how)
            return measured_or_flag(below, not found.derived, flags)
        if found.below_entry:
            top = (
                t("pay.top_above", "the top of the range does not")
                if found.high is not None
                else t("pay.no_top", "no upper figure stated")
            )
            message = "starts below your floor, {top}{how}"
            flags.append(Message.of("job.below_floor_at_entry", message, quote, top=top, how=how))
        return None

    def contract(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        """Set aside only when every contract the job offers is excluded."""
        offered = job["extraction"].contract_type
        values = {contract.value for contract in offered}
        if not values or not values <= self.excluded_contract_types:
            return None
        quote = "; ".join(dict.fromkeys(contract.quote for contract in offered))
        found = " or ".join(sorted(values))
        reason = Message.of(
            "job.excluded_contract_type", "contract {found}, which you excluded", quote, found=found
        )
        return measured_or_flag(reason, values <= MEASURED_CONTRACT_TYPES, flags)

    def seniority(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        """On the stated level only; an inferred one only ranks."""
        stated = job["extraction"].seniority_stated
        if not job["description"] or stated is None or stated.value not in self.excluded_seniority:
            return None
        message = "{level} level, which you excluded"
        reason = Message.of("job.excluded_seniority", message, stated.quote, level=stated.value)
        return measured_or_flag(reason, stated.value in MEASURED_SENIORITY, flags)

    def hidden_language(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        ad = _ad_language(job)
        if ad in self.hidden_ad_languages:
            return Message.of("job.ad_language", "ad in {language}, which you hide", language=ad)
        return None

    def languages(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        """Only languages the ad requires in words, not as one of an or-list, that you don't speak set the
        job aside, all named in one reason; a level above yours, a language maybe required, or an ad in one
        you don't speak, flags."""
        if not job["description"] or self.spoken is None:
            return None
        missing = []
        for found in job["extraction"].spoken_languages:
            known, quote, language = (
                rank.language_code(found.language) in self.spoken,
                found.quote,
                found.language,
            )
            if found.required == "required" and not known:
                missing.append(found)
            elif found.required == "required" and not rank.speaks(self.spoken, language, found.level):
                message = "requires {language} {level}, above your level"
                flags.append(
                    Message.of("job.required_language", message, quote, language=language, level=found.level)
                )
            if found.required == "unknown" and not known:
                flags.append(
                    Message.of(
                        "job.required_language_unknown", "may require {language}", quote, language=language
                    )
                )
        ad = _ad_language(job)
        if ad and ad not in self.spoken:
            flags.append(Message.of("job.ad_language_foreign", "ad in {language}", language=ad))
        if not missing:
            return None
        language = " and ".join(dict.fromkeys(found.language for found in missing))
        quote = "; ".join(dict.fromkeys(found.quote for found in missing))
        return Message.of("job.required_language", "requires {language}", quote, language=language)

    def evergreen(self, job: dict[str, Any], flags: list[Message]) -> Message | None:
        """An open application, not a specific vacancy: flagged, set aside with filters.hide_evergreen on."""
        found = job["extraction"].evergreen
        if not found:
            return None
        message = Message.of("job.evergreen", "open application, not a specific vacancy", found.quote)
        if self.hide_evergreen:
            return message
        flags.append(message)
        return None


def _ad_language(job: dict[str, Any]) -> str | None:
    """The language the ad is written in, read only from ad text."""
    found = job["extraction"].ad_language
    return found.value.lower() if job["description"] and found else None


def main_stack(job: dict[str, Any]) -> frozenset[str]:
    return frozenset(skill.id for skill in job["extraction"].primary_stack)


def named(stack: frozenset[str]) -> str:
    return " or ".join(sorted(display(skill) for skill in stack))


def measured_or_flag(reason: Message, measured: bool, flags: list[Message]) -> Message | None:
    """The reason itself on a measured value or a plain stated figure; else the same words as a flag (R2)."""
    if measured:
        return reason
    flags.append(reason)
    return None
