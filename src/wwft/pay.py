"""A job's pay against your floors: the one comparison the salary filter and the score share."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from wwft.messages import t

if TYPE_CHECKING:
    from wwft.extraction.models import Extraction, Salary

FULL_TIME_HOURS = 40  # the week part-time pay is pro-rated to
WEEKS_A_YEAR = 52


@dataclass(frozen=True)
class Floors:
    salary: dict[str, Any] | None  # yearly gross: the search's own, else your salary_floor
    part_time: dict[str, Any] | None
    day_rate: dict[str, Any] | None
    tolerance_pct: float
    assume_gross: bool  # salary.assume_gross_annual: compare annual pay with no gross or net word


@dataclass(frozen=True)
class Compared:
    """The stated range on the floor's basis and period, and the floor after its tolerance."""

    low: float | None
    high: float | None
    floor: float
    day_rate: bool
    notes: tuple[str, ...]  # how the figure was read: assumed gross, annualised, pro-rated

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


Reading = tuple[float, tuple[str, ...]]  # what the stated figure is multiplied by, and why


def compare(extraction: "Extraction", floors: Floors) -> Compared | NotCompared | None:
    """None when there is no pay, or no floor of its kind to compare it with."""
    pay = extraction.salary
    if pay is None:
        return None
    if pay.pay_basis == "day_rate":
        return _against(pay, floors.day_rate, floors, (1.0, ()))
    why = _not_comparable(extraction, pay, floors)
    if why:
        return NotCompared(why)
    reading = _yearly(extraction, pay)
    if isinstance(reading, NotCompared):
        return reading
    if extraction.working_time is None or extraction.working_time.value != "part_time":
        return _against(pay, floors.salary, floors, reading)
    if pay.period == "year" and pay.part_time_pay is None:
        # A part-time ad's RAL is its full-time equivalent unless it says it is the part-time pay.
        scale, notes = reading
        note = t("pay.full_time_equivalent", "a part-time ad's RAL, read as full time")
        return _against(pay, floors.salary, floors, (scale, (*notes, note)))
    return _part_time(extraction, pay, floors, reading)


def _not_comparable(extraction: "Extraction", pay: "Salary", floors: Floors) -> str | None:
    contracts = {contract.value for contract in extraction.contract_type}
    gross = pay.pay_basis in ("employee_gross", "hourly") or pay.ral  # hourly pay is quoted gross
    if pay.includes_variable:
        return t("pay.variable", "includes variable pay")
    if pay.doubtful:
        return t("pay.doubtful", "the amount or its unit is unclear")
    if pay.pay_basis == "freelance_fee" or contracts == {"freelance_vat"}:
        return t("pay.freelance", "a P.IVA fee, never compared with a salary floor")
    if pay.pay_basis == "employee_net":
        return t("pay.net", "net pay")
    if pay.pay_basis == "stipend":
        return t("pay.stipend", "a stipend")
    if not gross or (pay.pay_basis_assumed and not floors.assume_gross):
        return t("pay.basis_unknown", "gross or net not stated")
    return None


def _yearly(extraction: "Extraction", pay: "Salary") -> Reading | NotCompared:
    note = t("pay.assumed_gross", "assumed gross, the Italian convention")
    assumed = (note,) if pay.pay_basis_assumed else ()
    if pay.pay_basis == "hourly":
        hours = extraction.hours_per_week
        if hours is None:
            return NotCompared(t("pay.hourly", "hourly pay with no weekly hours"))
        note = t("pay.annual_hours", "annualised from {hours:g} hours a week", hours=hours.value)
        return hours.value * WEEKS_A_YEAR, (note,)
    if pay.period == "year":
        return 1.0, assumed
    payments = pay.payments_per_year
    if pay.period == "month" and payments:
        note = t("pay.annual_payments", "annualised over {count} payments", count=payments.value)
        return float(payments.value), (*assumed, note)
    if pay.period == "month":
        return NotCompared(t("pay.monthly", "monthly pay with no number of payments a year"))
    return NotCompared(t("pay.period", "pay period not stated"))


def _part_time(
    extraction: "Extraction", pay: "Salary", floors: Floors, reading: Reading
) -> Compared | NotCompared | None:
    """Against part_time_floor, else pro-rated to full time; never against the full-time floor as it is."""
    scale, notes = reading
    if floors.part_time is not None:
        note = t("pay.part_time_floor", "part-time, against your part_time_floor")
        return _against(pay, floors.part_time, floors, (scale, (*notes, note)))
    hours = extraction.hours_per_week
    if hours is None:
        return NotCompared(
            t("pay.part_time", "part-time with no weekly hours; set part_time_floor to compare it")
        )
    note = t("pay.pro_rated", "pro-rated to full time from {hours:g} hours a week", hours=hours.value)
    return _against(pay, floors.salary, floors, (scale * FULL_TIME_HOURS / hours.value, (*notes, note)))


def _against(
    pay: "Salary", floor: dict[str, Any] | None, floors: Floors, reading: Reading
) -> Compared | NotCompared | None:
    if floor is None:
        return None
    if pay.currency != floor["currency"]:
        stated = pay.currency or t("pay.no_currency", "no currency")
        return NotCompared(
            t(
                "pay.currency",
                "pay in {stated}, your floor in {floor}",
                stated=stated,
                floor=floor["currency"],
            )
        )
    scale, notes = reading
    low, high = (None if amount is None else amount * scale for amount in (pay.min, pay.max))
    amount = floor["amount"] * (1 - floors.tolerance_pct / 100)
    return Compared(low, high, amount, pay.pay_basis == "day_rate", notes)
