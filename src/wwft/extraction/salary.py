"""Pay and day rates, read only where an amount sits beside a salary word or a currency with a period."""

import re
from bisect import bisect_right
from functools import cache, reduce
from typing import Literal, NamedTuple

from wwft.extraction.models import Salary
from wwft.extraction.vocabulary import any_of
from wwft.packs import PayWords, SalaryPeriod, installed_packs, union_words

_CODES = {
    "€": "EUR",
    "eur": "EUR",
    "euro": "EUR",
    "$": "USD",
    "usd": "USD",
    "£": "GBP",
    "gbp": "GBP",
    "chf": "CHF",
}
_CURRENCY = r"€|\$|£|EUR(?:O)?|USD|GBP|CHF"
_GROUP = "[.,'’ \u00a0\u202f]"
_NUMBER = rf"(?<![\d.,'’])(?:[1-9]\d{{0,2}}(?:{_GROUP}\d{{3}})+(?:[.,]\d{{1,2}})?|\d+(?:[.,]\d+)?)(?!\d)"
_OPEN_MIN = r"from|ab|starting at"
_OPEN_MAX = r"up to|bis zu"


def _amount(n: str) -> str:
    return (
        rf"(?:(?P<{n}c>{_CURRENCY})\s?)?(?P<{n}>{_NUMBER})(?:\s?(?P<{n}k>[kK](?![a-z])))?"
        rf"(?:\s?(?P<{n}s>{_CURRENCY}))?"
    )


_KEYWORD = (
    r"\w*gehalt|salary|salaire|compensation|pay|wage|remuneration|range[sd]?|ranging|base|day rate|"
    r"daily rate|hourly rate|tagessatz|stundensatz"
)
_AFTER_KEYWORD = r"[\W_]|ote|is|of|between|von|from|ab|for this role"
_PERIOD_BEFORE_WORDS: dict[SalaryPeriod, str] = {
    "year": r"annual|yearly|jahres|jährlich",
    "day": r"day rate|daily rate|tagessatz",
    "hour": r"hourly rate|stundensatz",
}
ANNUAL_SIZE = 10_000
_PERIOD_WORDS: dict[SalaryPeriod, str] = {
    "year": r"per year|a year|/\s?year|/\s?yr|annual|annum|p\.a\.|yearly|jährlich|pro jahr",
    "hour": r"per hour|an hour|/\s?hour|/\s?hr|/h(?![a-z])|hourly|pro stunde",
    "month": r"per month|a month|/\s?month|monthly|pro monat",
    "day": r"per day|a day|/\s?day|daily|tagessatz|pro tag|day rate",
}
_NOT_PAY_AFTER = (
    r"million|mln|mil\b|bn|billion|m\b|employees|users|customers|per (?:word|task|article|\d|click|page)"
)
_NOT_PAY_BEFORE = (
    r"bonus|revenue|funding|raised|valuation|budget|voucher|equity|allowance|stipend(?![a-z])|reimburs"
)
_GROSS = r"(?<!\w)gross(?!\w)"
_NET = r"(?<![\w.])net(?!\w)"
_AMBIGUOUS = re.compile(r"\s?[A-Z]{3}/[A-Z]{3}")
_FIELD_LABEL = re.compile(r"(?:^|(?<=\n))Salary:[ \t]*\Z")
LOOKBEHIND = 90
LOOKAHEAD = 60
FIELD_REACH = 30


class _Patterns(NamedTuple):
    amounts: re.Pattern[str]
    open_min: re.Pattern[str]
    keyword: re.Pattern[str]
    after_keyword: re.Pattern[str]
    period_after: dict[SalaryPeriod, re.Pattern[str]]
    period_before: dict[SalaryPeriod, re.Pattern[str]]
    not_pay_after: re.Pattern[str]
    not_pay_before: re.Pattern[str]
    gross: re.Pattern[str]
    net: re.Pattern[str]
    gross_term: re.Pattern[str]
    term: re.Pattern[str]


def _periods(
    core: dict[SalaryPeriod, str], pack: dict[SalaryPeriod, list[str]], form: str
) -> dict[SalaryPeriod, re.Pattern[str]]:
    return {
        period: re.compile(form.format(f"{core.get(period, '(?!)')}|{any_of(pack.get(period, []))}"), re.I)
        for period in dict.fromkeys([*core, *pack])
    }


@cache
def _patterns() -> _Patterns:
    """Core's words and the installed packs': the market's language reads through its pack."""
    packs = installed_packs()
    pay = reduce(union_words, (pack.pay_words for pack in packs), PayWords())
    terms = [(pack.salary.term, pack.salary.basis) for pack in packs if pack.salary and pack.salary.term]
    gross_terms = any_of(term for term, basis in terms if basis == "gross")
    open_min, open_max = f"{_OPEN_MIN}|{any_of(pay.open_min)}", f"{_OPEN_MAX}|{any_of(pay.open_max)}"
    return _Patterns(
        amounts=re.compile(
            rf"(?:(?P<open>{open_min}|{open_max})\s+)?{_amount('a')}"
            rf"(?:(?:\s*[-–—]\s*|/|\s+(?:to|bis|and|{any_of(pay.joins)})\s+){_amount('b')})?",
            re.IGNORECASE,
        ),
        open_min=re.compile(open_min, re.IGNORECASE),
        keyword=re.compile(rf"(?<!\w)(?:{_KEYWORD}|{any_of(pay.keywords)})(?![a-z])", re.IGNORECASE),
        after_keyword=re.compile(rf"(?:{_AFTER_KEYWORD}|{any_of(pay.lead)})*\Z", re.IGNORECASE),
        period_after=_periods(_PERIOD_WORDS, pay.period_after, r"^[^\n\d]{{0,12}}?(?:{})"),
        period_before=_periods(_PERIOD_BEFORE_WORDS, pay.period_before, "{}"),
        not_pay_after=re.compile(rf"^\s?(?:{_NOT_PAY_AFTER}|{any_of(pay.not_pay_after)})", re.I),
        not_pay_before=re.compile(rf"(?:{_NOT_PAY_BEFORE}|{any_of(pay.not_pay_before)})[^\n]{{0,25}}$", re.I),
        gross=re.compile(rf"{_GROSS}|(?<!\w)(?:{any_of(pay.gross)})", re.I),
        net=re.compile(rf"{_NET}|(?<!\w)(?:{any_of(pay.net)})", re.I),
        gross_term=re.compile(rf"(?<![A-Za-z])(?:{gross_terms})(?![A-Za-z])", re.I),
        term=re.compile(rf"(?<![A-Za-z])(?:{any_of(term for term, _ in terms)})(?![A-Za-z])"),
    )


def parse_number(raw: str) -> float:
    """ "30.000", "30,000" and "1 000" are thousands; "16.50", "16,5" and "1.000,50" carry decimals."""
    if raw.isdigit():
        return float(raw)
    grouped = re.fullmatch(rf"(\d{{1,3}}(?:{_GROUP}\d{{3}})*)(?:[.,](\d{{1,2}}))?", raw)
    if grouped is None:
        return float(raw.replace(",", "."))
    return float(re.sub(_GROUP, "", grouped[1]) + "." + (grouped[2] or "0"))


def _amounts_of(match: re.Match[str]) -> tuple[float, float | None, str | None] | None:
    """(low, high, currency); a "k" ends a range's thousands for both ends, and a lone "k" is unsure.

    "45/55.000" is 45,000 to 55,000: a low end under a thousand that is below the high end's thousands.
    """
    low = parse_number(match["a"])
    high = parse_number(match["b"]) if match["b"] else None
    code = match["ac"] or match["as"] or match["bc"] or match["bs"]
    thousands = bool(match["ak"]) + bool(match["bk"])
    if high is None:
        low *= 1000 if thousands else 1
    elif thousands == 2 or (match["bk"] and low < high):
        low, high = low * 1000, high * 1000
    elif thousands:
        return None
    elif low < min(1000, high / 1000):
        low *= 1000
    return low, high, _CODES[code.lower()] if code else None


def _bounds(match: re.Match[str], low: float, high: float | None) -> tuple[float | None, float | None]:
    opening = match.group("open")
    if high is not None:
        return min(low, high), max(low, high)
    if opening is None:
        return low, low
    return (low, None) if _patterns().open_min.fullmatch(opening) else (None, low)


def _stated_period(patterns: dict[SalaryPeriod, re.Pattern[str]], text: str) -> SalaryPeriod | None:
    return next((period for period, pattern in patterns.items() if pattern.search(text)), None)


def _doubtful(biggest: float, currency: str | None, period: str | None, unit_stated: bool) -> bool:
    return not unit_stated or currency is None or (period in {"year", "month"} and biggest < 1000)


def _basis(patterns: _Patterns, context: str, start: int, end: int) -> Literal["gross", "net"] | None:
    """The gross or net word nearest the figure, else the gross a market's term (RAL) implies."""
    bases: dict[Literal["gross", "net"], re.Pattern[str]] = {"gross": patterns.gross, "net": patterns.net}
    found = [
        (max(m.start() - end, start - m.end()), b) for b, p in bases.items() for m in p.finditer(context)
    ]
    return min(found)[1] if found else "gross" if patterns.gross_term.search(context) else None


def _read(text: str, match: re.Match[str], keyword: bool) -> Salary | None:
    amounts = _amounts_of(match)
    if amounts is None or amounts[0] <= 0:
        return None
    low, high, currency = amounts
    before = text[max(0, match.start() - LOOKBEHIND) : match.start()]
    after = text[match.end() : match.end() + LOOKAHEAD]
    patterns = _patterns()
    if patterns.not_pay_after.match(after) or patterns.not_pay_before.search(before):
        return None
    stated = _stated_period(patterns.period_after, after) or _stated_period(
        patterns.period_before, before[-40:]
    )
    if not (keyword or (currency and stated)):
        return None
    lower, upper = _bounds(match, low, high)
    biggest = max(v for v in (lower, upper) if v is not None)
    context = before[-70:] + match.group(0) + after
    ral = bool(patterns.term.search(context))
    period = stated or ("year" if (currency or ral) and biggest >= ANNUAL_SIZE else None)
    currency = None if _AMBIGUOUS.match(after) else currency
    return Salary(
        quote=match.group(0),
        confidence=0.9 if keyword and currency else 0.75,
        min=lower,
        max=upper,
        currency=currency,
        period=period,
        gross_net=_basis(
            patterns, context, len(context) - len(after) - len(match[0]), len(context) - len(after)
        ),
        ral=ral,
        doubtful=_doubtful(biggest, currency, period, stated is not None),
    )


def _distinct(found: list[Salary]) -> Salary | None:
    return found[0] if found and len({(f.min, f.max, f.period) for f in found}) == 1 else None


def salary(text: str) -> Salary | None:
    """The pay a listing states: its words (beside a salary word first) before its "Salary:" field.

    None when the best source states two different amounts.
    """
    patterns = _patterns()
    tiers: list[list[Salary]] = [[], [], []]
    ends = [m.end() for m in patterns.keyword.finditer(text)]
    for match in patterns.amounts.finditer(text):
        nearest = bisect_right(ends, match.start()) - 1
        keyword = (
            nearest >= 0
            and match.start() - ends[nearest] <= LOOKBEHIND
            and patterns.after_keyword.match(text, ends[nearest], match.start()) is not None
        )
        if not (keyword or match["ac"] or match["as"] or match["bc"] or match["bs"]):
            continue
        field = _FIELD_LABEL.search(text, max(0, match.start() - FIELD_REACH), match.start())
        if read := _read(text, match, keyword):
            tiers[2 if field else 0 if keyword else 1].append(read)
    return next((_distinct(found) for found in tiers if found), None)
