"""Pay and day rates, read only where an amount sits beside a salary word or a currency with a period."""

import re
from bisect import bisect_right
from collections.abc import Mapping
from functools import cache
from typing import Any, Literal, NamedTuple

from wwft.extraction.models import ContractType, PayBasis, Quoted, Salary, Stated
from wwft.extraction.vocabulary import ABBREVIATION_SAFE_CLAUSE_END, any_of, negator_before, whole
from wwft.packs import (
    MarketPack,
    PaymentsPerYear,
    PayWords,
    SalaryConvention,
    SalaryPeriod,
    installed_packs,
    markets_for,
    union_words,
)
from wwft.pay import FULL_TIME_HOURS
from wwft.sources import market_of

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
# A "$" after any other letter (R$, NZ$, HK$) is no currency wwft knows.
_CURRENCY = r"€|(?<![A-Za-z])(?:US|CA?|AU?)?\$|£|EUR(?:O)?|USD|GBP|CHF"
_GROUP = "[.,'’ \u00a0\u202f]"
_NUMBER = rf"(?<![\d.,'’])(?:[1-9]\d{{0,2}}(?:{_GROUP}\d{{3}})+(?:[.,]\d{{1,2}})?|\d+(?:[.,]\d+)?)(?!\d)"
_OPEN_MIN = r"from|ab|starting at"
_OPEN_MAX = r"up to|bis zu"


def _amount(n: str, thousands: str) -> str:
    return (
        rf"(?:(?P<{n}c>{_CURRENCY})\s?)?(?P<{n}>{_NUMBER})(?:\s?(?P<{n}k>[kK](?![a-z])|(?:{thousands})(?!\w)))?"
        rf"(?:\s?(?P<{n}s>{_CURRENCY}))?"
    )


_KEYWORD = (
    r"\w*gehalt|salary|salaire|compensation|pay|wage|remuneration|range[sd]?|ranging|base|day rate|"
    r"daily rate|hourly rate|tagessatz|stundensatz"
)
# Disjoint: "(" is either a closed aside ("RAL base (14 mensilità) di") or opens the amount's own.
_AFTER_KEYWORD = (
    r"\([^()\n]{0,30}\)|\((?![^()\n]{0,30}\))|[^\w(]|_|ote|is|of|between|von|from|ab|for this role"
)
_PERIOD_BEFORE_WORDS: dict[SalaryPeriod, str] = {
    "year": r"annual|yearly|jahres|jährlich",
    "month": r"monthly|monatlich",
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
    r"million|mln|mil\b|bn|billion|m\b|employees|users|customers|"
    r"per (?:word|task|article|{count}|click|page)|(?:gross )?margin|[°ºª]"  # an ordinal, never an amount
)
_NOT_PAY_BEFORE = (
    r"bonus|revenue|funding|raised|valuation|budget|voucher|equity|allowance|stipend(?![a-z])|reimburs|margin"
)
_GROSS = r"(?<!\w)gross(?!\w)(?!\s+(?:margin|profit|revenue|sales))"
_NET = r"(?<![\w.])net(?!\w)"
_TARGET = r"(?<!\w)ote(?!\w)|on[- ]target earnings|\w*zielgehalt"
_FREELANCE = r"freelancer?"
# A word before an amount reaches it only within its own clause.
_CLAUSE = rf"(?:(?!{ABBREVIATION_SAFE_CLAUSE_END.pattern})[^\n])"
_LABEL = re.compile(r"[^\n.;:]{0,60}:\s*\Z")  # "Range RAL riparametrata al part-time 30 ore: 30k-32k"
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
    single: re.Pattern[str]  # one amount: the first end of a range whose second end is not pay
    open_min: re.Pattern[str]
    keyword: re.Pattern[str]
    keyword_next: re.Pattern[str]
    basis_next: re.Pattern[str]
    after_keyword: re.Pattern[str]
    period_after: dict[SalaryPeriod, re.Pattern[str]]
    period_before: dict[SalaryPeriod, re.Pattern[str]]
    not_pay_after: re.Pattern[str]
    not_pay_before: re.Pattern[str]
    gross: re.Pattern[str]
    net: re.Pattern[str]
    term_before: re.Pattern[str]
    term_after: re.Pattern[str]
    target: re.Pattern[str]
    internship: re.Pattern[str]
    freelance: re.Pattern[str]
    label: re.Pattern[str]
    payments: dict[PaymentsPerYear, re.Pattern[str]]
    part_time_pay: re.Pattern[str]
    conventions: dict[str, SalaryConvention]  # country: the pay convention its market pack states
    packs: list[MarketPack]


def _periods(
    core: dict[SalaryPeriod, str], pack: dict[SalaryPeriod, list[str]], form: str
) -> dict[SalaryPeriod, re.Pattern[str]]:
    """A pack's period word is a whole word: "annui" is not the start of "annuity"."""
    return {
        period: re.compile(
            form.format(f"{core.get(period, '(?!)')}|(?:{any_of(pack.get(period, []))})(?!\\w)"), re.I
        )
        for period in dict.fromkeys([*core, *pack])
    }


def _period_after(pay: PayWords) -> dict[SalaryPeriod, re.Pattern[str]]:
    """A period word in the amount's clause, or an attached one right after it ("40 € ora")."""
    words = _periods(
        _PERIOD_WORDS,
        pay.period_after,
        rf"^(?:(?!{ABBREVIATION_SAFE_CLAUSE_END.pattern})[^\n\d]){{{{0,12}}}}?(?:{{}})",
    )
    attached = _periods(
        {}, pay.period_attached, rf"^\s?(?:{{}})(?=\s*(?:\Z|\)|\n|{ABBREVIATION_SAFE_CLAUSE_END.pattern}))"
    )
    return {
        period: re.compile(
            f"{words[period].pattern}|{attached[period].pattern}"
            if period in attached
            else words[period].pattern,
            re.I,
        )
        for period in words | attached
    }


@cache
def _patterns() -> _Patterns:
    """Core's words and the installed packs': the market's language reads through its pack."""
    packs = installed_packs()
    pay = union_words(PayWords(), *(pack.pay_words for pack in packs))
    terms = [
        pack.salary.term
        for pack in packs
        if pack.salary and pack.salary.term and pack.salary.basis == "gross"
    ]
    open_min, open_max = f"{_OPEN_MIN}|{any_of(pay.open_min)}", f"{_OPEN_MAX}|{any_of(pay.open_max)}"
    # The phrases first: "RAL + variabile" is one keyword, not "RAL".
    keywords = rf"{any_of([*pay.target, *pay.stipend, *pay.keywords])}|{_TARGET}|{_KEYWORD}"
    thousands = any_of(pay.thousands)
    one = rf"(?:(?P<open>{open_min}|{open_max})\s+)?{_amount('a', thousands)}"
    join = rf"(?:\s*[-–—]\s*|/|\s+(?:to|bis|and|{any_of(pay.joins)})\s+)"
    term = rf"(?<![A-Za-z])(?:{any_of(terms)})(?![A-Za-z])"
    count = rf"(?!{any_of(words for counts in pay.payments.values() for words in counts)})\d"
    not_pay_word = rf"{_NOT_PAY_BEFORE}|(?<!\w)(?:{any_of(pay.not_pay_before)})"
    basis_word = rf"{_GROSS}|{_NET}|{whole(any_of([*pay.gross, *pay.net]))}"
    return _Patterns(
        amounts=re.compile(rf"{one}(?:{join}{_amount('b', thousands)})?", re.IGNORECASE),
        single=re.compile(rf"{one}(?:(?!){_amount('b', thousands)})?", re.IGNORECASE),
        open_min=re.compile(open_min, re.IGNORECASE),
        keyword=re.compile(rf"(?<!\w)(?:{keywords})(?![a-z])", re.IGNORECASE),
        keyword_next=re.compile(rf"\s*(?:(?:{any_of(pay.lead)})\s+)?(?:{keywords})(?![a-z])", re.IGNORECASE),
        basis_next=re.compile(rf"\s*(?:{basis_word})", re.I),
        after_keyword=re.compile(rf"(?:{_AFTER_KEYWORD}|{any_of(pay.lead)})*\Z", re.IGNORECASE),
        period_after=_period_after(pay),
        period_before=_periods(_PERIOD_BEFORE_WORDS, pay.period_before, rf"(?:{{}}){_CLAUSE}{{{{0,40}}}}$"),
        not_pay_after=re.compile(
            rf"^\s?(?:{_NOT_PAY_AFTER.format(count=count)}|{any_of(pay.not_pay_after)})", re.I
        ),
        # A pay word between ("welfare aziendale e RAL di 32.000 €") makes the amount pay again; a gross or
        # net word does not ("premio lordo annuo 3.000 €").
        not_pay_before=_before(not_pay_word, 25, rf"(?<!\w)(?!{basis_word})(?:{keywords})"),
        gross=re.compile(rf"{_GROSS}|(?<!\w)(?:{any_of(pay.gross)})", re.I),
        net=re.compile(rf"{_NET}|(?<!\w)(?:{any_of(pay.net)})", re.I),
        term_before=_before(term, 40, "(?!)"),
        term_after=re.compile(rf"^\s?\(?{term}"),
        target=_before(rf"{_TARGET}|(?<!\w)(?:{any_of(pay.target)})", 40, "(?!)"),
        internship=re.compile(whole(any_of(pay.internship)), re.I),
        freelance=re.compile(whole(f"{_FREELANCE}|{any_of(pay.freelance)}"), re.I),
        label=re.compile(whole(any_of(pay.labels)), re.I),
        payments={n: re.compile(whole(any_of(words)), re.I) for n, words in pay.payments.items()},
        part_time_pay=re.compile(whole(_part_time_words(pay.part_time_pay)), re.I),
        conventions={pack.country: pack.salary for pack in packs if pack.salary},
        packs=packs,
    )


def _before(words: str, reach: int, stop: str) -> re.Pattern[str]:
    """Words that end in the same clause as the amount they come before, with no `stop` words between."""
    return re.compile(
        rf"(?:{words})(?:(?!{stop}|{ABBREVIATION_SAFE_CLAUSE_END.pattern})[^\n]){{0,{reach}}}$", re.I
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
    code = _currency(match)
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
    """Vouched: the market's pay term, or a stated unit and currency; under 1,000 only a day or hour rate."""
    return not vouched or (biggest < 1000 and period not in {"day", "hour"})


def _basis(patterns: _Patterns, context: str, start: int, end: int) -> Literal["gross", "net"] | None:
    """The gross or net word nearest the figure in its clause."""
    bases: dict[Literal["gross", "net"], re.Pattern[str]] = {"gross": patterns.gross, "net": patterns.net}
    found = [
        (max(m.start() - end, start - m.end()), b) for b, p in bases.items() for m in p.finditer(context)
    ]
    return min(found)[1] if found else None


class _Figure(NamedTuple):
    """What the words in one figure's clause say about it, and whether the ad offers an internship."""

    period: SalaryPeriod | None
    currency: str | None
    ral: bool  # the market's gross term labels it
    internship: bool
    word: Literal["gross", "net"] | None
    freelance: bool
    internship_ad: bool


def _pay_basis(figure: _Figure, convention: SalaryConvention | None) -> tuple[PayBasis | None, bool]:
    """The basis the figure's clause states, else its market's convention (assumed)."""
    basis = (
        _ON_PERIOD.get(figure.period)
        or ("stipend" if figure.internship and not figure.ral else None)
        or (_ON_WORD[figure.word] if figure.word else None)
        or ("employee_gross" if figure.ral else None)
        or ("freelance_fee" if figure.freelance else None)
        or ("stipend" if figure.internship_ad else None)
    )
    if (
        basis
        or convention is None
        or (figure.period, figure.currency) != (convention.period, convention.currency)
    ):
        return basis, False
    return _ON_WORD[convention.basis], True


def _read(
    text: str, match: re.Match[str], keyword: bool, convention: SalaryConvention | None, internship_ad: bool
) -> Salary | None:
    amounts = _amounts_of(match)
    if amounts is None or amounts[0] <= 0:
        return None
    low, high, currency = amounts
    before = text[max(0, match.start() - LOOKBEHIND) : match.start()]
    after = text[match.end() : match.end() + LOOKAHEAD]
    patterns = _patterns()
    if patterns.not_pay_after.match(after) or patterns.not_pay_before.search(before):
        return None
    stated = _stated_period(patterns.period_after, after)
    ral = bool(patterns.term_before.search(before) or patterns.term_after.match(after))
    if ral:
        stated = "month" if stated == "month" else "year"  # a RAL is yearly ("RAL 2.100 lordi/mese" aside)
    stated = stated or _stated_period(patterns.period_before, before)
    if not (keyword or (currency and stated)):
        return None
    lower, upper = _bounds(match, low, high)
    biggest = max(v for v in (lower, upper) if v is not None)
    head = ABBREVIATION_SAFE_CLAUSE_END.split(before)[-1]
    clause = head + match.group(0) + ABBREVIATION_SAFE_CLAUSE_END.split(after)[0]
    period = stated or ("year" if (currency or ral) and biggest >= ANNUAL_SIZE else None)
    currency = None if _AMBIGUOUS.match(after) else currency
    word = _basis(patterns, clause, len(head), len(head) + len(match[0]))
    found = (patterns.internship.search(clause), patterns.freelance.search(clause))
    basis, assumed = _pay_basis(
        _Figure(period, currency, ral, bool(found[0]), word, bool(found[1]), internship_ad), convention
    )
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
    if best and field and _differ(field, best):
        return best.model_copy(update={"field_disagrees": field.quote})
    return best


def _differ(field: Salary, best: Salary) -> bool:
    """Amount or currency differ, or the period, where the pay field states one."""
    stated = (field.min, field.max, field.currency) != (best.min, best.max, best.currency)
    return stated or field.period not in (None, best.period)


def _payments(text: str) -> Stated[PaymentsPerYear] | None:
    """The most payments a year the ad states ("13a e 14a mensilità" is 14)."""
    found = [(n, m[0]) for n, pattern in _patterns().payments.items() if (m := pattern.search(text))]
    if not found:
        return None
    count, quote = max(found)
    return Stated[PaymentsPerYear](value=count, quote=quote, confidence=0.9)


def _beside_keyword(text: str, match: re.Match[str], ends: list[int], priced: bool) -> bool:
    """A salary word just before the amount ("RAL: 30.000") or labelling a priced one ("Range RAL …: 30k");
    after it, a salary word for a priced amount ("39.000€ Fixgehalt") or a gross or net word for a bare one
    ("1.500 netti"; a priced one reads with its period).
    """
    patterns = _patterns()
    nearest = bisect_right(ends, match.start()) - 1
    if nearest >= 0 and match.start() - ends[nearest] <= LOOKBEHIND:
        between = (ends[nearest], match.start())
        if patterns.after_keyword.match(text, *between) or (_priced(match) and _LABEL.match(text, *between)):
            return True
    if priced:
        return patterns.keyword_next.match(text, match.end()) is not None
    return patterns.basis_next.match(text, match.end()) is not None


def _currency(match: re.Match[str]) -> str | None:
    return match["ac"] or match["as"] or match["bc"] or match["bs"]


def _priced(match: re.Match[str]) -> bool:
    return bool(_currency(match) or match["ak"] or match["bk"])


def _first_end_alone(text: str, match: re.Match[str]) -> re.Match[str]:
    """ "RAL 30.000 € e 14 mensilità": a range whose second end is not pay is its first end alone."""
    patterns = _patterns()
    if not (match["b"] and patterns.not_pay_after.match(text[match.end() : match.end() + LOOKAHEAD])):
        return match
    return patterns.single.match(text, match.start()) or match


def pay_country(job: Mapping[str, Any]) -> str | None:
    """The job's country, else the one market its searches found it in, else the one its location names.

    A pay convention is a market's; an ATS board's scope is a company, not a market.
    """
    if job.get("country"):
        return str(job["country"])
    packs = _patterns().packs
    scopes = {market_of(listing["scope"]) for listing in job.get("listings", [])}
    countries = {pack.country for pack in packs if pack.country.lower() in scopes}
    if not countries:
        named = markets_for([place for place in (job.get("location") or "").split(" · ") if place], packs)
        countries = {pack.country for pack in packs if pack.id in named}
    return countries.pop() if len(countries) == 1 else None


_HOURS = r"\d+(?:[.,]\d+)?"


def _part_time_words(words: list[str]) -> str:
    return any_of(words).replace(r"\ ", r"[\s-]+").replace(re.escape("{hours}"), _HOURS)


def _part_time_pay(text: str) -> Quoted | None:
    """Pay scaled to a full-time week ("sulle 40 ore") is the full-time figure, not part-time pay."""
    for found in _patterns().part_time_pay.finditer(text):
        hours = re.search(_HOURS, found[0])
        full_time = hours is not None and parse_number(hours[0]) >= FULL_TIME_HOURS
        if not full_time and not negator_before(text, found.start()):
            return Quoted(quote=found[0], confidence=0.85)
    return None


def salary(text: str, country: str | None, offered: set[ContractType]) -> tuple[Salary | None, Salary | None]:
    """The fixed pay a listing states and the target pay beside it, from its words before its "Salary:" field.

    An ad that states only a target keeps it as the pay, marked as including variable pay. None when the
    best source states two different amounts. In an internship ad, pay its clause leaves open is a stipend.
    """
    patterns = _patterns()
    convention = patterns.conventions.get(country or "")
    tiers: list[list[Salary]] = [[], [], []]
    ends = [m.end() for m in patterns.keyword.finditer(text)]
    # "Fisso 1.200 €": a bare gross, net or fixed word labels only a priced amount.
    labelled = sorted([*ends, *(m.end() for m in patterns.label.finditer(text))])
    for joined in patterns.amounts.finditer(text):
        match = _first_end_alone(text, joined)
        currency = bool(_currency(match))
        keyword = _beside_keyword(text, match, labelled if _priced(match) else ends, currency)
        if not (keyword or currency):
            continue
        field = _FIELD_LABEL.search(text, max(0, match.start() - FIELD_REACH), match.start())
        if read := _read(text, match, keyword, convention, "internship" in offered):
            tiers[_FIELD_TIER if field else 0 if keyword else 1].append(read)
    fixed = _choose([[s for s in tier if not s.includes_variable] for tier in tiers])
    target = _choose([[s for s in tier if s.includes_variable] for tier in tiers])
    pay, target = (fixed, target) if fixed else (target, None)
    update = {"payments_per_year": _payments(text), "part_time_pay": _part_time_pay(text)}
    return pay and pay.model_copy(update=update), target
