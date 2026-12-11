"""Pay and day rates, read only where an amount sits beside a salary word or a currency with a period."""

import re
from bisect import bisect_right
from collections.abc import Callable
from functools import cache

from wwft.extraction.models import Salary, SalaryPeriod
from wwft.extraction.vocabulary import any_of
from wwft.packs import MarketPack, installed_packs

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
_OPEN_MIN = {"from", "ab", "da", "starting at"}
_OPEN_MAX = {"up to", "bis zu", "fino a"}


def _amount(n: str) -> str:
    return (
        rf"(?:(?P<{n}c>{_CURRENCY})\s?)?(?P<{n}>{_NUMBER})(?:\s?(?P<{n}k>[kK](?![a-z])))?"
        rf"(?:\s?(?P<{n}s>{_CURRENCY}))?"
    )


_AMOUNTS = re.compile(
    rf"(?:(?P<open>{'|'.join(sorted(_OPEN_MIN | _OPEN_MAX))})\s+)?{_amount('a')}"
    rf"(?:(?:\s*[-–—]\s*|/|\s+(?:to|bis|a|e|and)\s+){_amount('b')})?",
    re.IGNORECASE,
)
_KEYWORD = (
    r"\w*gehalt|salary|salario|salaire|compensation|pay|wage|ral|retribuzione|stipendio|paga|"
    r"compenso|remuneration|range[sd]?|ranging|base|day rate|daily rate|hourly rate|tariffa|tagessatz|"
    r"stundensatz"
)
_AFTER_KEYWORD = r"[\W_]|ote|is|of|between|von|tra|from|ab|della|di|for this role"
_PERIOD_BEFORE_WORDS: dict[SalaryPeriod, str] = {
    "year": r"annual|yearly|jahres|jährlich|annuo|annua|annuale",
    "day": r"day rate|daily rate|tariffa giornaliera|tagessatz",
    "hour": r"hourly rate|tariffa oraria|stundensatz",
}
_PERIOD_BEFORE = {period: re.compile(words, re.IGNORECASE) for period, words in _PERIOD_BEFORE_WORDS.items()}
ANNUAL_SIZE = 10_000
_PERIOD_WORDS: dict[SalaryPeriod, str] = {
    "year": r"per year|a year|/\s?year|/\s?yr|annual|annum|p\.a\.|"
    r"yearly|jährlich|pro jahr|all'anno|annui|"
    r"annuo",
    "hour": r"per hour|an hour|/\s?hour|/\s?hr|/h(?![a-z])|hourly|all'ora|pro stunde|/ora",
    "month": r"per month|a month|/\s?month|monthly|al mese|mensil[ie]|pro monat",
    "day": r"per day|a day|/\s?day|daily|al giorno|/giorno|tagessatz|pro tag|day rate",
}
_PERIODS = {
    period: re.compile(rf"^[^\n\d]{{0,12}}?(?:{words})", re.IGNORECASE)
    for period, words in _PERIOD_WORDS.items()
}
_NOT_PAY_AFTER = re.compile(
    r"^\s?(?:million|mln|mil\b|bn|billion|m\b|employees|users|customers|dipendenti|per (?:word|task|"
    r"article|\d|click|page))",
    re.I,
)
_NOT_PAY_BEFORE = re.compile(
    r"(?:bonus|revenue|funding|raised|valuation|fatturato|budget|voucher|equity|allowance|stipend(?![a-z])|"
    r"reimburs)[^\n]{0,25}$",
    re.I,
)
_GROSS = r"gross|brutt[oa]|lord[oa]|(?<![A-Za-z])RAL(?![A-Za-z])"
_NET = r"(?<![a-z])net(?![a-z])|netto"
_RAL = re.compile(r"(?<![A-Za-z])RAL(?![A-Za-z])")
_AMBIGUOUS = re.compile(r"\s?[A-Z]{3}/[A-Z]{3}")
_FIELD_LABEL = re.compile(r"(?:^|(?<=\n))Salary:[ \t]*\Z")
LOOKBEHIND = 90
LOOKAHEAD = 60
FIELD_REACH = 30


@cache
def _pack_words() -> tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str], re.Pattern[str]]:
    """(salary word, what may sit between it and the amount, gross, net) from core and the installed packs."""
    packs = installed_packs()
    picks: tuple[Callable[[MarketPack], list[str]], ...] = (
        lambda pack: pack.salary_words,
        lambda pack: pack.salary_lead_words,
        lambda pack: pack.gross_words,
        lambda pack: pack.net_words,
    )
    keyword, lead, gross, net = (any_of(word for pack in packs for word in pick(pack)) for pick in picks)
    return (
        re.compile(rf"(?<!\w)(?:{_KEYWORD}|{keyword})(?![a-z])", re.IGNORECASE),
        re.compile(rf"(?:{_AFTER_KEYWORD}|{lead})*\Z", re.IGNORECASE),
        re.compile(rf"{_GROSS}|(?<!\w)(?:{gross})(?!\w)", re.IGNORECASE),
        re.compile(rf"{_NET}|(?<!\w)(?:{net})(?!\w)", re.IGNORECASE),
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
    opening = (match.group("open") or "").lower()
    if high is not None:
        return min(low, high), max(low, high)
    if opening in _OPEN_MIN:
        return low, None
    return (None, low) if opening in _OPEN_MAX else (low, low)


def _period_after(after: str) -> SalaryPeriod | None:
    return next((period for period, pattern in _PERIODS.items() if pattern.search(after)), None)


def _doubtful(biggest: float, currency: str | None, period: str | None, unit_stated: bool) -> bool:
    return not unit_stated or currency is None or (period in {"year", "month"} and biggest < 1000)


def _read(text: str, match: re.Match[str], keyword: bool) -> Salary | None:
    amounts = _amounts_of(match)
    if amounts is None or amounts[0] <= 0:
        return None
    low, high, currency = amounts
    before = text[max(0, match.start() - LOOKBEHIND) : match.start()]
    after = text[match.end() : match.end() + LOOKAHEAD]
    if _NOT_PAY_AFTER.match(after) or _NOT_PAY_BEFORE.search(before):
        return None
    stated = _period_after(after) or next(
        (period for period, pattern in _PERIOD_BEFORE.items() if pattern.search(before[-40:])), None
    )
    if not (keyword or (currency and stated)):
        return None
    lower, upper = _bounds(match, low, high)
    biggest = max(v for v in (lower, upper) if v is not None)
    period = stated or ("year" if currency and biggest >= ANNUAL_SIZE else None)
    currency = None if _AMBIGUOUS.match(after) else currency
    context = before[-70:] + match.group(0) + after
    _, _, gross, net = _pack_words()
    return Salary(
        quote=match.group(0),
        confidence=0.9 if keyword and currency else 0.75,
        min=lower,
        max=upper,
        currency=currency,
        period=period,
        gross_net="gross" if gross.search(context) else "net" if net.search(context) else None,
        ral=bool(_RAL.search(context)),
        doubtful=_doubtful(biggest, currency, period, stated is not None),
    )


def _distinct(found: list[Salary]) -> Salary | None:
    return found[0] if found and len({(f.min, f.max, f.period) for f in found}) == 1 else None


def salary(text: str) -> Salary | None:
    """The pay a listing states: its words (beside a salary word first) before its "Salary:" field.

    None when the best source states two different amounts.
    """
    keywords, after_keyword, _, _ = _pack_words()
    tiers: list[list[Salary]] = [[], [], []]
    ends = [m.end() for m in keywords.finditer(text)]
    for match in _AMOUNTS.finditer(text):
        nearest = bisect_right(ends, match.start()) - 1
        keyword = (
            nearest >= 0
            and match.start() - ends[nearest] <= LOOKBEHIND
            and after_keyword.match(text, ends[nearest], match.start()) is not None
        )
        if not (keyword or match["ac"] or match["as"] or match["bc"] or match["bs"]):
            continue
        field = _FIELD_LABEL.search(text, max(0, match.start() - FIELD_REACH), match.start())
        if read := _read(text, match, keyword):
            tiers[2 if field else 0 if keyword else 1].append(read)
    return next((_distinct(found) for found in tiers if found), None)
