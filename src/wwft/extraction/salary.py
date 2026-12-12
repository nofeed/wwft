"""Pay and day rates, read only where an amount sits beside a salary word or a currency with a period."""

import re
from bisect import bisect_right
from functools import cache
from typing import Literal, NamedTuple

from wwft.extraction.models import PayBasis, Salary, Stated
from wwft.extraction.vocabulary import any_of
from wwft.packs import PaymentsPerYear, PayWords, SalaryConvention, SalaryPeriod, installed_packs, union_words

_CODES = {
    "€": "EUR",
    "eur": "EUR",
    "euro": "EUR",
    "$": "USD",
    "us$": "USD",
    "usd": "USD",
    "c$": "CAD",
    "ca$": "CAD",
    "a$": "AUD",
    "au$": "AUD",
    "£": "GBP",
    "gbp": "GBP",
    "chf": "CHF",
}
_CURRENCY = r"€|(?<![A-Za-z])(?:US|CA?|AU?)\$|\$|£|EUR(?:O)?|USD|GBP|CHF"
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
    r"million|mln|mil\b|bn|billion|m\b|employees|users|customers|per (?:word|task|article|\d|click|page)|"
    r"[°ºª]"  # an ordinal, never an amount
)
_NOT_PAY_BEFORE = (
    r"bonus|revenue|funding|raised|valuation|budget|voucher|equity|allowance|stipend(?![a-z])|reimburs"
)
_GROSS = r"(?<!\w)gross(?!\w)(?!\s+(?:margin|profit|revenue|sales))"
_NET = r"(?<![\w.])net(?!\w)"
_TARGET = r"(?<!\w)ote(?!\w)|on[- ]target earnings|\w*zielgehalt"
_FREELANCE = r"freelancer?"
# A word before an amount reaches it only within its own clause.
_CLAUSE = r"(?:(?![.;!?]\s|,\s)[^\n])"
_ON_PERIOD: dict[SalaryPeriod | None, PayBasis] = {"day": "day_rate", "hour": "hourly"}
_ON_WORD: dict[Literal["gross", "net"], PayBasis] = {"gross": "employee_gross", "net": "employee_net"}
_AMBIGUOUS = re.compile(r"\s?[A-Z]{3}/[A-Z]{3}")
_FIELD_LABEL = re.compile(r"(?:^|(?<=\n))Salary:[ \t]*\Z")
LOOKBEHIND = 90
LOOKAHEAD = 60
FIELD_REACH = 30
_FIELD_TIER = 2


class _Patterns(NamedTuple):
    amounts: re.Pattern[str]
    open_min: re.Pattern[str]
    keyword: re.Pattern[str]
    keyword_next: re.Pattern[str]
    after_keyword: re.Pattern[str]
    period_after: dict[SalaryPeriod, re.Pattern[str]]
    period_before: dict[SalaryPeriod, re.Pattern[str]]
    not_pay_after: re.Pattern[str]
    not_pay_before: re.Pattern[str]
    gross: re.Pattern[str]
    net: re.Pattern[str]
    gross_term: re.Pattern[str]
    term: re.Pattern[str]
    target: re.Pattern[str]
    stipend: re.Pattern[str]
    freelance: re.Pattern[str]
    payments: dict[PaymentsPerYear, re.Pattern[str]]
    conventions: dict[str, SalaryConvention]  # country: the pay convention its market pack states


def _periods(
    core: dict[SalaryPeriod, str], pack: dict[SalaryPeriod, list[str]], form: str
) -> dict[SalaryPeriod, re.Pattern[str]]:
    """A pack's period word is a whole word: "ora" (hour) is not the start of "orario"."""
    return {
        period: re.compile(
            form.format(f"{core.get(period, '(?!)')}|(?:{any_of(pack.get(period, []))})(?!\\w)"), re.I
        )
        for period in dict.fromkeys([*core, *pack])
    }


@cache
def _patterns() -> _Patterns:
    """Core's words and the installed packs': the market's language reads through its pack."""
    packs = installed_packs()
    pay = union_words(PayWords(), *(pack.pay_words for pack in packs))
    terms = [(pack.salary.term, pack.salary.basis) for pack in packs if pack.salary and pack.salary.term]
    gross_terms = any_of(term for term, basis in terms if basis == "gross")
    open_min, open_max = f"{_OPEN_MIN}|{any_of(pay.open_min)}", f"{_OPEN_MAX}|{any_of(pay.open_max)}"
    # The phrases first: "RAL + variabile" is one keyword, not "RAL".
    keywords = rf"{any_of([*pay.target, *pay.stipend, *pay.keywords])}|{_KEYWORD}"
    return _Patterns(
        amounts=re.compile(
            rf"(?:(?P<open>{open_min}|{open_max})\s+)?{_amount('a')}"
            rf"(?:(?:\s*[-–—]\s*|/|\s+(?:to|bis|and|{any_of(pay.joins)})\s+){_amount('b')})?",
            re.IGNORECASE,
        ),
        open_min=re.compile(open_min, re.IGNORECASE),
        keyword=re.compile(rf"(?<!\w)(?:{keywords})(?![a-z])", re.IGNORECASE),
        keyword_next=re.compile(rf"\s*(?:(?:{any_of(pay.lead)})\s+)?(?:{keywords})(?![a-z])", re.IGNORECASE),
        after_keyword=re.compile(rf"(?:{_AFTER_KEYWORD}|{any_of(pay.lead)})*\Z", re.IGNORECASE),
        period_after=_periods(_PERIOD_WORDS, pay.period_after, r"^[^\n\d]{{0,12}}?(?:{})"),
        period_before=_periods(_PERIOD_BEFORE_WORDS, pay.period_before, "{}"),
        not_pay_after=re.compile(rf"^\s?(?:{_NOT_PAY_AFTER}|{any_of(pay.not_pay_after)})", re.I),
        not_pay_before=_before(rf"{_NOT_PAY_BEFORE}|(?<!\w)(?:{any_of(pay.not_pay_before)})", 25),
        gross=re.compile(rf"{_GROSS}|(?<!\w)(?:{any_of(pay.gross)})", re.I),
        net=re.compile(rf"{_NET}|(?<!\w)(?:{any_of(pay.net)})", re.I),
        gross_term=re.compile(rf"(?<![A-Za-z])(?:{gross_terms})(?![A-Za-z])", re.I),
        term=re.compile(rf"(?<![A-Za-z])(?:{any_of(term for term, _ in terms)})(?![A-Za-z])"),
        target=_before(rf"{_TARGET}|(?<!\w)(?:{any_of(pay.target)})", 40),
        stipend=_before(rf"(?<!\w)(?:{any_of(pay.stipend)})", 40),
        freelance=re.compile(rf"(?<!\w)(?:{_FREELANCE}|{any_of(pay.freelance)})(?!\w)", re.I),
        payments={n: re.compile(rf"(?<!\w)(?:{any_of(words)})", re.I) for n, words in pay.payments.items()},
        conventions={pack.country: pack.salary for pack in packs if pack.salary},
    )


def _before(words: str, reach: int) -> re.Pattern[str]:
    """Words that end in the same clause as the amount they come before."""
    return re.compile(rf"(?:{words}){_CLAUSE}{{0,{reach}}}$", re.I)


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


def _doubtful(biggest: float, period: str | None, vouched: bool) -> bool:
    """Vouched: the market's pay term, or a stated unit and currency."""
    return not vouched or (period in {"year", "month"} and biggest < 1000)


def _basis(patterns: _Patterns, context: str, start: int, end: int) -> Literal["gross", "net"] | None:
    """The gross or net word nearest the figure, else the gross a market's term (RAL) implies."""
    bases: dict[Literal["gross", "net"], re.Pattern[str]] = {"gross": patterns.gross, "net": patterns.net}
    found = [
        (max(m.start() - end, start - m.end()), b) for b, p in bases.items() for m in p.finditer(context)
    ]
    return min(found)[1] if found else "gross" if patterns.gross_term.search(context) else None


class _Ad(NamedTuple):
    """What the whole ad says about its pay: a self-employed fee, and its market's convention."""

    freelance: bool
    convention: SalaryConvention | None


class _Basis(NamedTuple):
    word: Literal["gross", "net"] | None
    stipend: bool
    ral: bool


def _pay_basis(found: _Basis, period: SalaryPeriod | None, ad: _Ad) -> tuple[PayBasis | None, bool]:
    """The basis the ad states, else its market's convention for a figure of that period (assumed)."""
    basis = (
        _ON_PERIOD.get(period)
        or ("stipend" if found.stipend else None)
        or ("freelance_fee" if ad.freelance and not found.ral else None)
        or (_ON_WORD[found.word] if found.word else None)
    )
    if basis or ad.convention is None or period != ad.convention.period:
        return basis, False
    return _ON_WORD[ad.convention.basis], True


def _read(text: str, match: re.Match[str], keyword: bool, ad: _Ad) -> Salary | None:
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
    word = _basis(patterns, context, len(context) - len(after) - len(match[0]), len(context) - len(after))
    basis, assumed = _pay_basis(_Basis(word, bool(patterns.stipend.search(before)), ral), period, ad)
    return Salary(
        quote=match.group(0),
        confidence=0.9 if keyword and currency else 0.75,
        min=lower,
        max=upper,
        currency=currency,
        period=period,
        ral=ral,
        pay_basis=basis,
        pay_basis_assumed=assumed,
        includes_variable=bool(patterns.target.search(before)),
        doubtful=_doubtful(biggest, period, ral or bool(stated and currency)),
    )


def _distinct(found: list[Salary]) -> Salary | None:
    return found[0] if found and len({(f.min, f.max, f.period) for f in found}) == 1 else None


def _choose(tiers: list[list[Salary]]) -> Salary | None:
    """The best source that states pay decides; the pay field it beats is kept when it says otherwise."""
    said = next((i for i, found in enumerate(tiers) if found), None)
    if said is None:
        return None
    best, field = _distinct(tiers[said]), _distinct(tiers[_FIELD_TIER]) if said < _FIELD_TIER else None
    if best and field and (field.min, field.max) != (best.min, best.max):
        return best.model_copy(update={"field_disagrees": field.quote})
    return best


def _payments(text: str) -> Stated[PaymentsPerYear] | None:
    """The most payments a year the ad states ("13a e 14a mensilità" is 14)."""
    found = [(n, m[0]) for n, pattern in _patterns().payments.items() if (m := pattern.search(text))]
    if not found:
        return None
    count, quote = max(found)
    return Stated[PaymentsPerYear](value=count, quote=quote, confidence=0.9)


def _beside_keyword(text: str, match: re.Match[str], ends: list[int], currency: bool) -> bool:
    """A salary word just before the amount ("RAL: 30.000"), or after a priced one ("39.000€ Fixgehalt")."""
    patterns = _patterns()
    nearest = bisect_right(ends, match.start()) - 1
    before = (
        nearest >= 0
        and match.start() - ends[nearest] <= LOOKBEHIND
        and patterns.after_keyword.match(text, ends[nearest], match.start()) is not None
    )
    return before or (currency and patterns.keyword_next.match(text, match.end()) is not None)


def salary(text: str, country: str | None) -> tuple[Salary | None, Salary | None]:
    """The fixed pay a listing states and the target pay beside it, from its words before its "Salary:" field.

    An ad that states only a target keeps it as the pay, marked as including variable pay. None when the
    best source states two different amounts.
    """
    patterns = _patterns()
    ad = _Ad(bool(patterns.freelance.search(text)), patterns.conventions.get(country or ""))
    tiers: list[list[Salary]] = [[], [], []]
    ends = [m.end() for m in patterns.keyword.finditer(text)]
    for match in patterns.amounts.finditer(text):
        currency = bool(match["ac"] or match["as"] or match["bc"] or match["bs"])
        keyword = _beside_keyword(text, match, ends, currency)
        if not (keyword or currency):
            continue
        field = _FIELD_LABEL.search(text, max(0, match.start() - FIELD_REACH), match.start())
        if read := _read(text, match, keyword, ad):
            tiers[_FIELD_TIER if field else 0 if keyword else 1].append(read)
    fixed = _choose([[s for s in tier if not s.includes_variable] for tier in tiers])
    target = _choose([[s for s in tier if s.includes_variable] for tier in tiers])
    pay, target = (fixed, target) if fixed else (target, None)
    return pay and pay.model_copy(update={"payments_per_year": _payments(text)}), target
