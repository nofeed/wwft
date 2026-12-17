"""A job's pay against your floors: the one comparison the salary filter and the score share."""

from dataclasses import dataclass
from datetime import date
from importlib.resources import files
from typing import TYPE_CHECKING, Annotated, Any, NamedTuple, TypedDict

from pydantic import AfterValidator, ConfigDict, Field, TypeAdapter, with_config

from wwft.messages import t
from wwft.packs import Currency

if TYPE_CHECKING:
    from wwft.extraction.models import Extraction, Salary

FULL_TIME_HOURS = 40  # the week part-time pay is pro-rated to; a stated week this long is full time
WEEKS_A_YEAR = 52
SELF_EMPLOYED = frozenset({"freelance_vat", "collaboration"})  # contracts a day rate is quoted for


def _iso_day(text: str) -> str:
    date.fromisoformat(text)
    return text


def _no_euro(per_eur: dict[str, float]) -> dict[str, float]:
    if "EUR" in per_eur:
        raise ValueError("EUR is always 1; give the other currencies")
    return per_eur


@with_config(ConfigDict(extra="forbid"))
class CurrencyRates(TypedDict):
    """Units of each currency one euro buys, as of a day (the ECB reference rates' form)."""

    as_of: Annotated[str, AfterValidator(_iso_day)]
    per_eur: Annotated[
        dict[Currency, Annotated[float, Field(gt=0, allow_inf_nan=False)]], AfterValidator(_no_euro)
    ]


RATES = TypeAdapter(CurrencyRates)
ECB_SNAPSHOT = RATES.validate_json(files("wwft").joinpath("currency_rates.json").read_text())


def convert(rates: CurrencyRates, amount: float, source: str, target: str) -> float | None:
    per_eur = rates["per_eur"] | {"EUR": 1.0}
    if source not in per_eur or target not in per_eur:
        return None
    return amount / per_eur[source] * per_eur[target]


@dataclass(frozen=True)
class Floors:
    salary: dict[str, Any] | None  # yearly gross: the search's own, else your salary_floor
    part_time: dict[str, Any] | None
    day_rate: dict[str, Any] | None
    tolerance_pct: float
    assume_gross: bool  # salary.assume_gross_annual: compare annual pay with no gross or net word
    rates: CurrencyRates  # a floor in another currency is converted to the pay's


@dataclass(frozen=True)
class Compared:
    """The stated range on the floor's basis and period, and the floor after its tolerance."""

    low: float | None
    high: float | None
    floor: float
    day_rate: bool
    notes: tuple[str, ...]  # how the figure was read: assumed gross, annualised, pro-rated
    derived: bool  # scaled by payments, hours, part-time wording or a rate: below the floor only flags (R2)

    @property
    def below_top(self) -> bool:
        return self.high is not None and self.high < self.floor

    @property
    def below_entry(self) -> bool:
        return self.low is not None and self.low < self.floor

    def fit(self) -> float | None:
        """1 when all the range is at or above the floor, 0 when all of it is below, else the share above."""
        if self.below_top:
            return 0.0
        if self.low is not None and not self.below_entry:
            return 1.0
        if self.low is None or self.high is None:
            return None
        return (self.high - self.floor) / (self.high - self.low)


@dataclass(frozen=True)
class NotCompared:
    why: str


class Reading(NamedTuple):
    scale: float  # what the stated figure is multiplied by
    notes: tuple[str, ...]
    derived: bool


def compare(extraction: "Extraction", floors: Floors) -> Compared | NotCompared | None:
    """None when there is no pay, or no floor of its kind to compare it with."""
    pay = extraction.salary
    if pay is None:
        return None
    why = _not_comparable(extraction, pay, floors)
    if why:
        return NotCompared(why)
    if pay.pay_basis == "day_rate":
        return _against(pay, floors.day_rate, floors, Reading(1.0, (), False))
    hours = None if extraction.hours_per_week is None else extraction.hours_per_week.value
    reading = _yearly(pay, hours)
    if isinstance(reading, NotCompared):
        return reading
    worded = extraction.working_time is not None and extraction.working_time.value == "part_time"
    if not (worded if hours is None else hours < FULL_TIME_HOURS):  # stated hours outrank the words
        return _against(pay, floors.salary, floors, reading)
    if pay.period == "year" and pay.part_time_pay is None:
        # A part-time ad's RAL is its full-time equivalent unless it says it is the part-time pay.
        note = t("pay.full_time_equivalent", "a part-time ad's RAL, read as full time")
        return _against(pay, floors.salary, floors, reading._replace(notes=(*reading.notes, note)))
    return _part_time(pay, hours, floors, reading)


def _not_comparable(extraction: "Extraction", pay: "Salary", floors: Floors) -> str | None:
    contracts = {contract.value for contract in extraction.contract_type}
    gross = pay.pay_basis in ("employee_gross", "hourly") or pay.ral  # hourly pay is quoted gross
    if pay.includes_variable:
        return t("pay.variable", "includes variable pay")
    if pay.doubtful:
        return t("pay.doubtful", "the amount or its unit is unclear")
    if pay.pay_basis == "day_rate" and contracts and not contracts & SELF_EMPLOYED:
        return t("pay.day_wage", "an employee's day wage, never compared with a day rate floor")
    if pay.pay_basis == "day_rate":
        return None
    if pay.pay_basis == "freelance_fee" or contracts == {"freelance_vat"}:
        return t("pay.freelance", "a P.IVA fee, never compared with a salary floor")
    if pay.pay_basis == "employee_net":
        return t("pay.net", "net pay")
    if pay.pay_basis == "stipend":
        return t("pay.stipend", "a stipend")
    if not gross or (pay.pay_basis_assumed and not floors.assume_gross):
        return t("pay.basis_unknown", "gross or net not stated")
    return None


def _yearly(pay: "Salary", hours: float | None) -> Reading | NotCompared:
    note = t("pay.assumed_gross", "assumed gross, the Italian convention")
    assumed = (note,) if pay.pay_basis_assumed else ()
    if pay.pay_basis == "hourly":
        if hours is None:
            return NotCompared(t("pay.hourly", "hourly pay with no weekly hours"))
        note = t("pay.annual_hours", "annualised from {hours:g} hours a week", hours=hours)
        return Reading(hours * WEEKS_A_YEAR, (note,), True)
    if pay.period == "year" and hours is not None and hours > FULL_TIME_HOURS:
        assumed = (*assumed, t("pay.long_week", "for {hours:g} hours a week", hours=hours))
    if pay.period == "year":
        return Reading(1.0, assumed, False)
    payments = pay.payments_per_year
    if pay.period == "month" and payments:
        note = t("pay.annual_payments", "annualised over {count} payments", count=payments.value)
        return Reading(float(payments.value), (*assumed, note), True)
    if pay.period == "month":
        return NotCompared(t("pay.monthly", "monthly pay with no number of payments a year"))
    return NotCompared(t("pay.period", "pay period not stated"))


def _part_time(
    pay: "Salary", hours: float | None, floors: Floors, reading: Reading
) -> Compared | NotCompared | None:
    """Against part_time_floor, else pro-rated to full time; never against the full-time floor as it is."""
    scale, notes, _ = reading
    if floors.part_time is not None:
        note = t("pay.part_time_floor", "part-time, against your part_time_floor")
        return _against(pay, floors.part_time, floors, Reading(scale, (*notes, note), True))
    if hours is None:
        return NotCompared(
            t("pay.part_time", "part-time with no weekly hours; set part_time_floor to compare it")
        )
    note = t("pay.pro_rated", "pro-rated to full time from {hours:g} hours a week", hours=hours)
    return _against(
        pay, floors.salary, floors, Reading(scale * FULL_TIME_HOURS / hours, (*notes, note), True)
    )


def _against(
    pay: "Salary", floor: dict[str, Any] | None, floors: Floors, reading: Reading
) -> Compared | NotCompared | None:
    if floor is None:
        return None
    amount, notes, derived = floor["amount"], reading.notes, reading.derived
    if pay.currency != floor["currency"]:
        if not pay.currency:
            stated = t("pay.no_currency", "no currency")
            message = "pay in {stated}, your floor in {floor}"
            return NotCompared(t("pay.currency", message, stated=stated, floor=floor["currency"]))
        converted = convert(floors.rates, amount, floor["currency"], pay.currency)
        if converted is None:
            message = "pay in {stated}, your floor in {floor}, and no rate between them"
            return NotCompared(t("pay.no_rate", message, stated=pay.currency, floor=floor["currency"]))
        line = "your floor {amount} {floor} is {converted:.0f} {stated} at the rates of {as_of}"
        values = {"floor": floor["currency"], "stated": pay.currency, "as_of": floors.rates["as_of"]}
        notes = (*notes, t("pay.converted", line, amount=amount, converted=converted, **values))
        amount, derived = converted, True
    low, high = (None if figure is None else figure * reading.scale for figure in (pay.min, pay.max))
    amount = amount * (100 - floors.tolerance_pct) / 100
    return Compared(low, high, amount, pay.pay_basis == "day_rate", notes, derived)
