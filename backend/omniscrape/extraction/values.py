"""Recognise and parse typed values: money, numbers, dates, emails, phones, places, experience.

`find_*` functions search inside longer text, `is_*` functions judge a whole value, `parse_*` functions convert one.
Every pattern uses bounded repeats, so hostile input can't make them slow.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache

from omniscrape.extraction.text import clean, tokens

# --------------------------------------------------------------------------- money

_SYMBOLS = {
    "US$": "USD", "CA$": "CAD", "C$": "CAD", "AU$": "AUD", "A$": "AUD", "NZ$": "NZD", "HK$": "HKD", "S$": "SGD", "R$": "BRL",
    "$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR", "₩": "KRW", "₽": "RUB", "₺": "TRY", "₪": "ILS", "฿": "THB",
    "₱": "PHP", "₦": "NGN", "₫": "VND", "₴": "UAH", "zł": "PLN", "Kč": "CZK", "Rs.": "INR", "Rs": "INR", "Fr.": "CHF",
}  # fmt: skip
_CODES = [
    "USD",
    "EUR",
    "GBP",
    "JPY",
    "INR",
    "KRW",
    "RUB",
    "TRY",
    "ILS",
    "THB",
    "PHP",
    "NGN",
    "VND",
    "UAH",
    "PLN",
    "CZK",
    "CHF",
    "SEK",
    "NOK",
    "DKK",
    "CAD",
    "AUD",
    "NZD",
    "HKD",
    "SGD",
    "BRL",
    "MXN",
    "ZAR",
    "CNY",
    "RMB",
    "AED",
    "SAR",
    "HUF",
    "RON",
    "BGN",
    "IDR",
    "MYR",
    "TWD",
    "ARS",
    "CLP",
    "COP",
    "PEN",
    "EGP",
    "KES",
    "PKR",
    "BDT",
    "ISK",
]
CURRENCY_CODES = frozenset(_CODES)
_CUR = (
    r"(?:(?:US|CA|C|AU|A|NZ|HK|S|R)?\$|[€£¥₹₩₽₺₪฿₱₦₫₴]|zł|Kč|\bkr\b\.?|\bRs\b\.?|\bFr\.|\b(?:"
    + "|".join(_CODES)
    + r")\b)"
)
# "1,234.56", "1.234,56", "2,45,678.90" (Indian grouping), "1 234,56", ".5", "0.00001234", "4.2e-7"
_NUM = (
    r"(?<!\d)(?:\d{1,2}(?:,\d{2}){1,9},\d{3}(?:\.\d{1,300})?"
    r"|\d{1,3}(?:[.,'’\u00a0\u202f ]\d{3}){1,12}(?:[.,]\d{1,300})?"
    r"|(?:\d{1,300}(?:[.,]\d{1,300})?|(?<![\w.,])\.\d{1,300})(?:[eE][-+]?\d{1,3}(?!\w)|\s?[½¼¾⅓⅔⅛⅜⅝⅞]| [1-7]/[2-8](?![\d/]))?|[½¼¾⅓⅔⅛⅜⅝⅞])(?!\d)"
)
# What a letter or word after a number multiplies it by
_FACTORS = {"k": 1e3, "l": 1e5, "cr": 1e7} | dict.fromkeys(("m", "mn", "mm"), 1e6)
_FACTORS |= dict.fromkeys(("b", "bn", "md", "mds"), 1e9) | dict.fromkeys(("t", "tn", "bio"), 1e12)
_SCALE_WORDS = {
    1e3: "thousand thousands tausend tsd duizend tusen tusind mila tys тыс",
    1e5: "lakh lakhs lac lacs लाख",
    1e6: "million millions mio mln mill millionen millón millones milhão milhões milione milioni miljoen miljon miljoner milion miliony milionów milyon juta triệu млн",
    1e7: "crore crores करोड़",
    1e9: "billion billions bln mrd mia mld mlrd milliard milliards milliarde milliarden miliardo miliardi miljard miljarder miliard miliardy miliardów milyar miliar bilhão bilhões tỷ млрд",
    1e12: "trillion trillions trln billionen billones biljoen trilhão trilhões trilyon triliun трлн",
}  # fmt: skip
_FACTORS |= {word: factor for factor, words in _SCALE_WORDS.items() for word in words.split()} | {
    "mil millones": 1e9
}
_LAKH_CRORE = r"[Ll](?:akh|ac)s?\s?(?:[Cc]rores?|CR|[Cc]r)"  # "1.2 Lakh Cr"
_SCALE = (
    rf"(?:\s?(?:{_LAKH_CRORE}\.?|(?i:mil millones|"
    + "|".join(sorted((w for words in _SCALE_WORDS.values() for w in words.split()), key=len, reverse=True))
    + r")\.?|[kKmMbBtTL]|mn|Mn|MN|MM|bn|Bn|BN|tn|Tn|TN|Mds?|CR|[Cc]r\.?|Bio\.?(?=\s?(?:[€$£]|EUR|USD|CHF|Euro)))"
    r"(?![A-Za-z\u00c0-\u024f0-9²³]))"
)
# Amounts in several parts that add up: "1億2,541万6,877", "3천만", "1 crore 20 lakh"
_EAST = {"十": 10, "십": 10, "百": 1e2, "백": 1e2, "千": 1e3, "천": 1e3, "万": 1e4, "萬": 1e4, "만": 1e4, "億": 1e8, "亿": 1e8, "억": 1e8, "兆": 1e12, "조": 1e12}  # fmt: skip
_EAST_UNIT = r"[十百千십백천]?[万萬만億亿억兆조]|[百千백천]"
_PARTS = re.compile(rf"(?P<n>{_NUM})\s?(?P<k>{_EAST_UNIT}|[Cc]rores?|[Cc]r|[Ll]akhs?|[Ll]acs?)?")
_AMOUNT = (
    rf"(?:(?:{_NUM}\s?(?:{_EAST_UNIT})\s?){{1,5}}(?:(?:\d,\d{{3}}|\d{{1,4}})(?!\d|[.,]\d))?"
    rf"|{_NUM}\s?(?:[Cc]rores?|[Cc]r\.?)\s(?:and\s)?{_NUM}\s?(?:[Ll]akhs?|[Ll]acs?)(?![A-Za-z])|{_NUM})"
)
_OWN = rf"(?!(?>{_NUM})(?!\s{{0,2}}{_CUR}))"  # in "5 ₹299" the sign belongs to 299, in "5 €10 €" to 5
_MONEY = re.compile(
    rf"(?:(?P<c1>{_CUR})\s{{0,2}}(?:(?P<s1>[-−–])(?=[\d.])|(?P<o1>\()\s?)?)?(?P<n1>{_AMOUNT})(?:,[-–—]{{1,2}}(?!\d))?"
    rf"(?P<k1>{_SCALE})?(?(o1)\s?\)(?P<k0>{_SCALE})?)\s{{0,2}}(?:(?P<c2>{_CUR}){_OWN})?"
    rf"(?:\s{{0,3}}(?:-|–|—|~|to|bis|and|à|until)\s{{0,3}}(?P<c3>{_CUR})?\s{{0,2}}(?P<n2>{_AMOUNT})(?P<k2>{_SCALE})?\s{{0,2}}(?:(?P<c4>{_CUR}){_OWN})?)?"
)
_PERIOD = re.compile(
    r"^[^\w/]{0,3}(?:gross|brutto|brut|base)?[^\w/]{0,3}(?:(?:/|\bper\b|\ban?\b|\beach\b|\bpro\b|\bpar\b|\bpor\b|\bim\b)\s{0,2}"
    r"(?P<a>hour|hr|h|day|week|wk|month|mo|mth|year|yr|annum|stunde|tag|woche|monat|jahr|heure|jour|semaine|mois|an|hora|d[ií]a|semana|mes|año|anno|night)\b"
    r"|\b(?P<b>hourly|daily|weekly|monthly|yearly|annually|annual|p\.?\s?a\b\.?|p\.?\s?m\b\.?|jährlich|monatlich))",
    re.I,
)
_PERIODS = {
    "hour": "hour hr h stunde heure hora hourly", "day": "day tag jour dia día daily", "week": "week wk woche semaine semana weekly",
    "month": "month mo mth monat mois mes monthly pm monatlich", "night": "night",
    "year": "year yr annum jahr an año anno yearly annually annual pa jährlich",
}  # fmt: skip
_PERIOD_OF = {word: period for period, words in _PERIODS.items() for word in words.split()}


@dataclass(frozen=True, slots=True)
class Money:
    low: float
    high: float
    currency: str | None
    period: str | None
    text: str
    start: int
    end: int


def parse_number(text: str) -> float | None:
    """First number in the text, whatever the locale: "1.234,56", "1,234.56", "12 000", "4,5"."""
    match = re.search(rf"[-−]?\s?{_NUM}", text[:400])
    return _to_number(match.group()) if match else None


def _to_number(raw: str) -> float | None:
    """One matched number. A whole one comes back as int, so that a long one keeps every digit."""
    raw = raw.strip()
    if raw[-1:] in tuple("½¼¾⅓⅔⅛⅜⅝⅞") or re.search(r"\d [1-7]/[2-8]$", raw):  # "4½", "1 1/2"
        whole, part = (
            (raw[:-1], unicodedata.numeric(raw[-1]))
            if raw[-1] > "9"
            else (raw[:-4], int(raw[-3]) / int(raw[-1]))
        )
        start = _to_number(whole) if whole.strip() else 0
        return None if start is None else start - part if whole.startswith(("-", "−")) else start + part
    digits, _, exponent = raw.replace("−", "-").lower().partition("e")
    negative = digits.startswith("-")
    spaced = re.search(r"\d[\s'’]\d", digits)  # "1 234,567": the comma can only be the decimal separator
    digits = re.sub(r"[\s'’-]", "", digits)
    comma, dot = digits.rfind(","), digits.rfind(".")
    if comma >= 0 and dot >= 0:  # the later one is the decimal separator
        digits = digits.replace(",", "") if dot > comma else digits.replace(".", "").replace(",", ".")
    elif digits.count(",") > 1 or digits.count(".") > 1:
        digits = digits.replace(",", "").replace(".", "")
    elif comma >= 0:
        thousands = len(digits) - comma == 4 and not spaced and not digits.startswith("0")
        digits = digits.replace(",", "" if thousands else ".")
    try:
        value = int(digits) if digits.isdecimal() and not exponent else float(f"{digits}e{exponent or 0}")
    except ValueError:
        return None
    if not abs(value) < 1 << 63:  # beyond what databases and JSON readers take as a whole number
        value = float(value)
    return (-value if negative else value) if math.isfinite(value) else None


def multiply(value: float, factor: float) -> float:
    """5.2 million is 5200000, not 5200000.000000001."""
    whole = value * int(factor) if isinstance(value, int) else 0
    return whole if whole and whole < 1 << 63 else float(f"{value * factor:.15g}")


def _scaled(value: float, scale: str | None) -> float:
    word = (scale or "").strip().lower().rstrip(".")
    if not word:
        return value
    return multiply(value, 1e12 if re.fullmatch(_LAKH_CRORE, word) else _FACTORS[word])


# A letter that is a unit: "8,849 m" is a height and "24 t" a weight, while "52.3m" is a number of shares
SPACED_UNITS = re.compile(r"\s[mt]")
LENGTH_OR_WEIGHT = re.compile(r"\s?(?:[mtMT]|MM)")
TEMPERATURE = re.compile(r"\s?[Kk]")
_UNIT_AFTER = re.compile(
    r"\s?(?:sq|square|m[²2³3]|km|ft\b|feet|miles?|acres?|ha\b|hectares?|kg|tons?\b|tonnes?)", re.I
)
_PER_TIME = re.compile(r"\s?/\s?(?:s|sec|min|h|hr|ha)\b")


def parse_quantity(
    text: str, *, units: re.Pattern[str] | None = None, accounting: bool | None = True
) -> float | None:
    """The first number with its sign and scale: "52.3M", "−1.25%", "₹1.2 Lakh Cr", "▼ 0.35", "(1,204)" as accountants write it.

    `units` are the letters that are no scale here. `accounting` is False where "(128)" is 128, the number of reviews, and None
    where nobody knows. Then only a bracket after the currency, "$ (39)", is a minus.
    """
    money = next(iter_money(text[:400], "XXX", units=units, accounting=accounting), None)
    return money.low if money else None


def _currency_of(symbol: str | None) -> str | None:
    if not symbol:
        return None
    symbol = symbol.strip()
    return "CNY" if symbol == "RMB" else symbol if symbol in CURRENCY_CODES else _SYMBOLS.get(symbol)


_BLANK = " \t\u00a0\u202f"
_BRACKETS = re.compile(rf"\s*\(\s?([^()]{{1,80}}?)\s?\)({_SCALE})?(\s?{_CUR})?\s*")


def iter_money(
    text: str,
    default_currency: str | None = None,
    *,
    units: re.Pattern[str] | None = None,
    accounting: bool | None = True,
):
    """Amounts that carry a currency, with their sign, range and pay period. A default currency stands in for a missing one."""
    text = text[:100_000]
    if len(text) <= 120 and (whole := _BRACKETS.fullmatch(text)):  # "($4.5) million", "(1,204)"
        inside = whole[1] + (whole[2] or "") + (whole[3] or "")
        money = next(iter_money(inside, default_currency, units=units), None)
        if money and (money.start, money.end, money.period) == (0, len(inside), None):
            if accounting and money.low == money.high > 0:
                money = replace(money, low=-money.low, high=-money.high)
            yield replace(money, text=clean(text), start=0, end=len(text))
            return
    at = 0
    while match := _MONEY.search(text, at):
        at = match.end()
        own = match["c1"] or match["c2"]
        if match["c3"] and not own:  # "iPhone 15 - $799"
            at = match.start("c3")
            continue
        symbol = own or match["c4"]
        if not symbol and not default_currency:
            continue
        start, end = match.span()
        spaced = match["o1"] and text[match.end("c1")] != "("
        if spaced and text[start:end].strip() != text.strip():  # "Revenue in USD (2023)"
            continue
        currency = _currency_of(symbol) or default_currency
        low = _amount(match["n1"], currency)
        high = _amount(match["n2"], currency) if match["n2"] else None
        if low is None:
            continue
        scale = match["k1"] or match["k0"]
        if scale and units and not symbol and _is_unit(scale, text[match.end("k1") :][:20], units):
            scale = None
        letter = (scale or "").strip()
        if letter == "T" and match["c2"] == "€":  # German reports count in thousands of euros
            scale = "k"
        if letter == "L" and (currency != "INR" or low >= 100):
            # "₹85 L" are lakh, but a hundred of them would be a crore: "₹299 L" is a shirt in size L
            scale, end = None, end if match["n2"] or match["c2"] else match.end("n1")
        if high is not None:
            scale = scale or (match["k2"] if low < 1000 and low <= high else None)
            high = _scaled(high, match["k2"])
        low = _scaled(low, scale)
        minus = None if match["s1"] or match["o1"] else _minus_before(text, start, end, high is not None)
        if match["s1"] or (match["o1"] and accounting is not False) or minus is not None:
            low = -low
            start = start if minus is None else minus
        other = match["c3"] and _currency_of(match["c3"]) != currency
        if high is not None and (high < low or match["o1"] or other):  # "$5 - 3 pieces" is not a range
            high = None
            at = end = match.start("c3") if match["c3"] else match.start("n2")
        display = text[start:end]
        display = re.sub(r"\s*(?:-|–|—|~|to|bis|and|à|until)?\s*$", "", display) if high is None else display
        end = start + len(display)
        if text[end : end + 1] == "+":  # "$100,000+"
            display, end = display + "+", end + 1
        period = _PERIOD.match(text[end : end + 30])
        word = re.sub(r"[.\s]", "", (period["a"] or period["b"]).lower()) if period else ""
        if period:
            display = text[start : end + period.end()]
            end += period.end()
        yield Money(
            low, high if high is not None else low, currency, _PERIOD_OF.get(word), clean(display), start, end
        )


def _is_unit(scale: str, rest: str, units: re.Pattern[str]) -> bool:
    letter = scale.strip()
    if letter in ("m", "t") and _PER_TIME.match(rest):  # "12 m/s", "24t/h"
        return True
    return units.fullmatch(scale) is not None and not _UNIT_AFTER.match(rest)  # "1.2M sq ft" is 1.2 million


def _minus_before(text: str, start: int, end: int, ranged: bool) -> int | None:
    """Where the minus sign of the amount at `start` is. A dash after a word or an amount only separates: "A-12", "Pro – $5"."""
    gap = start
    while start - gap < 3 and gap > 0 and text[gap - 1] in _BLANK:
        gap -= 1
    sign = gap - 1
    if sign < 0 or text[sign] not in "-−–▼▾↓":
        return None
    if text[sign] in "▼▾↓":
        return sign
    last = text[sign - 1] if sign else ""
    if last == ":" and (gap < start or not text[start].isdigit()):  # "Salary:- ₹25,000"
        return None
    if gap == start:  # "-$5"
        return None if last.isalnum() or last in tuple(")%-−–$€£¥₹") else sign
    # "- $5" is a minus if nothing else is there, otherwise the bullet of a list or the dash after a name
    before = text[max(0, sign - 40) : sign].rstrip(_BLANK)
    alone = (not before and sign <= 40) or before.endswith(":")
    return sign if alone and not ranged and not re.search(r"[^\W\d_]", text[end : end + 40]) else None


# Where "120.000" is a hundred and twenty thousand. Without one of these, a single dot is a decimal point.
_DOT_THOUSANDS = frozenset(
    ["EUR", "BRL", "IDR", "TRY", "DKK", "NOK", "SEK", "ISK", "PLN", "CZK", "HUF", "RON", "ARS", "CLP", "COP", "VND"]
)  # fmt: skip


def _amount(raw: str, currency: str | None) -> float | None:
    if currency in _DOT_THOUSANDS and re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", raw):
        return int(raw.replace(".", ""))
    if not re.search(r"[^\W\d_eE]", raw):
        return _to_number(raw)
    total: float = 0
    for part in _PARTS.finditer(raw):
        value, unit = _to_number(part["n"]), (part["k"] or "").lower()
        if value is None:
            return None
        factor = math.prod(map(_EAST.get, unit)) if unit[-1:] in _EAST else _FACTORS.get(unit, 1)
        total += multiply(value, factor)
    return total


def is_pay(money: Money) -> bool:
    """The amount could be a wage: it names a pay period, or is large enough for a year."""
    return money.period in ("hour", "day", "week", "month", "year") or money.high >= 8000


def find_money(text: str, *, accounting: bool = True) -> Money | None:
    return next(iter_money(text, accounting=accounting), None)


_MONEY_LEAD = re.compile(
    r"(?:from|up to|starting (?:at|from)|as low as|ab|ca\.?|around|approx\.?|about|between|bis zu|à partir de|desde)\s*$",
    re.I,
)


def money_display(text: str, money: Money) -> str:
    """The amount as printed, with words such as "from" that change its meaning."""
    lead = _MONEY_LEAD.search(text[: money.start])
    return clean(text[lead.start() if lead else money.start : money.end])


def is_money(text: str) -> bool:
    """The whole value is an amount, apart from a few words such as "from" or "incl. VAT"."""
    money = find_money(text) if len(text) <= 120 else None
    return money is not None and len(tokens(text[: money.start])) <= 3 and len(tokens(text[money.end :])) <= 5


# --------------------------------------------------------------------------- dates

_MONTHS = {
    1: "january jan januar janvier enero gennaio janeiro januari", 2: "february feb februar février fevrier febrero febbraio fevereiro februari",
    3: "march mar märz maerz mars marzo março maart", 4: "april apr avril abril aprile", 5: "may mai mayo maggio maio mei",
    6: "june jun juni juin junio giugno junho", 7: "july jul juli juillet julio luglio julho", 8: "august aug août aout agosto augustus",
    9: "september sep sept septembre septiembre settembre setembro", 10: "october oct oktober okt octobre octubre ottobre outubro",
    11: "november nov novembre noviembre novembro", 12: "december dec dezember dez décembre decembre diciembre dicembre dezembro desember des",
}  # fmt: skip
_MONTH_OF = {name: number for number, names in _MONTHS.items() for name in names.split()}
_MON = "(?P<mon>" + "|".join(sorted(_MONTH_OF, key=len, reverse=True)) + r")\b\.?"
_TIME = r"(?:[T ,]{1,3}(?:at |um |à )?(?P<h>\d{1,2}):(?P<mi>\d{2})(?::(?P<s>\d{2})(?:\.\d{1,9})?)?\s?(?P<ap>[ap]\.?m\b\.?)?\s?(?P<tz>(?:UTC|GMT)?[+-]\d{2}:?\d{2}|Z|UTC|GMT)?)?"
_ISO = re.compile(r"(?<!\d)(?P<y>(?:19|20)\d{2})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})(?!\d)" + _TIME)
# A whole value. Long price series start before 1900 and often name only the month.
_ISO_MONTH = re.compile(r"(?:1[5-9]|20)\d{2}-(?:0[1-9]|1[0-2])")
_ISO_OLD = re.compile(r"(?P<y>1[5-8]\d{2})-(?P<m>\d{2})-(?P<d>\d{2})(?!\d)" + _TIME)
_NUMERIC = re.compile(
    r"(?<![\d.])(?P<a>\d{1,2})(?P<sep>[/.-])(?P<b>\d{1,2})(?P=sep)(?P<y>(?:19|20)\d{2}|\d{2})(?![\d])" + _TIME
)
_DAY_MONTH = re.compile(
    rf"(?<![\d.:])(?P<d>\d{{1,2}})(?:st|nd|rd|th|\.|º|er)?\s{{0,2}}(?:de |of |-|/)?{_MON}(?:,|\s|-|/|de |of |\.){{0,4}}(?P<y>(?:19|20)\d{{2}})?(?!\d)"
    + _TIME,
    re.I,
)
_MONTH_DAY = re.compile(
    rf"\b{_MON}\s{{0,2}}(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?!\d)(?:,?\s{{1,2}}(?P<y>(?:19|20)\d{{2}})(?!\d))?"
    + _TIME,
    re.I,
)
_MONTH_YEAR = re.compile(rf"\b{_MON},?\s{{1,2}}(?P<y>(?:19|20)\d{{2}})(?!\d)", re.I)
_UNIT = r"(?P<u>seconds?|secs?|minutes?|mins?|min|hours?|hrs?|h|days?|d|weeks?|wks?|w|months?|mos?|years?|yrs?|y|minuten?|stunden?|tag(?:en|e)?|wochen?|monat(?:en|e)?|jahr(?:en|e)?|heures?|jours?|semaines?|mois|ans?|horas?|d[ií]as?|semanas?|mes(?:es)?|años?)"
_AGO = re.compile(
    rf"\b(?:(?P<n>\d{{1,3}}|an?|one)\s?(?P<plus>\+)?\s?{_UNIT}\s{{1,2}}ago\b|(?:vor|il y a|hace)\s{{1,2}}(?P<n2>\d{{1,3}}|einem|einer|un|une|una)\s{{1,2}}{_UNIT.replace('<u>', '<u2>')}\b)",
    re.I,
)
_WORDS = re.compile(
    r"\b(?P<w>just now|just posted|today|heute|aujourd'hui|hoy|yesterday|gestern|hier|ayer|tomorrow|morgen)\b",
    re.I,
)
_UNIX = re.compile(r"\d{10}(?:\d{3})?")
_NTH = r"(?:st|nd|rd|th|\.)?"
_DASH = r"\s?(?:-|–|—|to|bis|until|&|and)\s?"
_MONTH_NAME = _MON.replace("(?P<mon>", "(?:")
# What follows the first day of "May 1-3, 2024", "28 Dec – 3 Jan 2025" and "Dec 28 – Jan 3, 2025"
_UP_TO = re.compile(
    rf"{_DASH}(?:(?P<before>{_MONTH_NAME})\s?)?(?P<d>\d{{1,2}}){_NTH}(?!\d)(?:[\s-]?(?:of |de )?(?P<after>{_MONTH_NAME}))?"
    r"(?:(?:,?\s{1,2}|-)(?P<y>(?:19|20)\d{2})(?!\d)|-(?P<yy>\d{2})(?![\d-]))?",
    re.I,
)
# The "1–" of "1–3 May 2024", but not the number in "Lecture 1 – 3 May 2024"
_FROM_DAY = re.compile(
    rf"(?:^|[^\w\s.:/-]\s?|[.:]\s|\b(?:from|vom|du|del|dal|on|am|dates?|mon|tue|wed|thu|fri|sat|sun|mo|di|mi|do|fr|sa|so)\.?\s)(?P<d>\d{{1,2}}){_NTH}{_DASH}$",
    re.I,
)
_CLOCK = re.compile(_TIME)
_SHORT_YEAR = re.compile(r"-(?P<a>\d{2})(?![\d-])|,?\s?['’](?P<b>\d{2})(?!\d)")
# Whole values only: "02 Jan 24", "May-24", "05/2024", "Q1 2024", "2024-W12", "in 3 days"
_DAY_MONTH_SHORT = re.compile(rf"(?P<d>\d{{1,2}})[ ./]{{1,2}}{_MON}[ ./]{{1,2}}(?P<y>\d{{2}})", re.I)
_MONTH_SHORT = re.compile(rf"{_MON}\s?[-'’]\s?(?P<y>\d{{2}})", re.I)
_MONTH_NUMBER = re.compile(
    r"(?P<m>0?[1-9]|1[0-2])[/.-](?P<y>(?:19|20)\d{2})|(?P<y2>(?:19|20)\d{2})[/.](?P<m2>0[1-9]|1[0-2])"
)
_QUARTER = re.compile(
    r"(?:Q(?P<q>[1-4])[ ,/-]{1,2}(?P<y>(?:19|20)\d{2})|(?P<y2>(?:19|20)\d{2})[ -]?Q(?P<q2>[1-4]))", re.I
)
_WEEK = re.compile(
    r"(?P<y>(?:19|20)\d{2})[ -]?W(?P<w>\d{2})|(?:W|week |KW ?)(?P<w2>\d{1,2})[ ,/]{1,2}(?P<y2>(?:19|20)\d{2})",
    re.I,
)
_AHEAD = re.compile(
    rf"(?:.*\s)?(?:in|dans|en)\s(?P<n>\d{{1,3}}|an?|one|einem|einer|un|une|una)\s{_UNIT}", re.I
)
_DATE_NOISE = frozenset(
    [
        "posted",
        "post",
        "published",
        "publish",
        "updated",
        "update",
        "date",
        "on",
        "at",
        "am",
        "the",
        "created",
        "listed",
        "since",
        "from",
        "added",
        "last",
        "modified",
        "veröffentlicht",
        "publié",
        "le",
        "publicado",
        "mon",
        "tue",
        "tues",
        "wed",
        "thu",
        "thur",
        "fri",
        "sat",
        "sun",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "montag",
        "dienstag",
        "mittwoch",
        "donnerstag",
        "freitag",
        "samstag",
        "sonntag",
        "by",
        "until",
        "bis",
        "closes",
        "closing",
        "deadline",
        "apply",
        "before",
        "expires",
    ]
)


@dataclass(frozen=True, slots=True)
class ParsedDate:
    iso: str  # 2025-01-31, 2025-01-31T10:00:00+00:00, or 2025-01 when no day is given
    start: int
    end: int
    ambiguous: str = ""  # why, in words
    relative: bool = False


def _build(
    match: re.Match[str], year: int, month: int, day: int, clock: re.Match[str] | None = None, **extra: object
) -> ParsedDate | None:
    """The date of a match. `clock` is a second match, for a time of day that comes after a year the first one did not see."""
    try:
        value = date(year, month, day)
    except ValueError:
        return None
    groups = (clock or match).groupdict()
    iso, end = value.isoformat(), (clock or match).end()
    if groups.get("h"):
        hour, minute, second = int(groups["h"]), int(groups["mi"]), int(groups["s"] or 0)
        half = (groups["ap"] or "").lower()[:1]
        hour = hour % 12 + (12 if half == "p" else 0) if half else hour
        if hour < 24 and minute < 60 and second < 60 and (hour or minute or second):
            zone = (groups["tz"] or "").upper()
            zone = zone if zone in ("UTC", "GMT") else zone.removeprefix("UTC").removeprefix("GMT")
            zone = "+00:00" if zone in ("Z", "UTC", "GMT") else zone[:3] + ":" + zone[-2:] if zone else ""
            iso += f"T{hour:02}:{minute:02}:{second:02}{zone}"
    return ParsedDate(iso, match.start(), end, **extra)  # type: ignore[arg-type]


def find_date(text: str, now: datetime | None = None, *, last: bool = False) -> ParsedDate | None:
    """First date in the text. Handles ISO, numeric, month names in six languages, and "3 days ago".

    Of a range such as "May 1-3, 2024" it is the first day, or with `last` the final one.
    """
    text = text[:2000]
    if not text:
        return None
    if last:
        days = [found for match in _ISO.finditer(text) if (found := _build(match, *_ymd(match)))]
        days = days or [found for match in _NUMERIC.finditer(text) if (found := _numeric(match))]
        if len(days) > 1:
            return days[-1]
    if (match := _ISO.search(text)) and (found := _build(match, *_ymd(match))):
        return found
    for pattern in (_DAY_MONTH, _MONTH_DAY):
        for match in pattern.finditer(text):
            month, day = _MONTH_OF[match["mon"].lower()], int(match["d"])
            clock, until = None, _up_to(text, match.end(), bool(match["y"]))
            if match["y"]:
                year = int(match["y"])
            elif short := _short_year(text, match):
                year, clock = short
                until = _up_to(text, clock.end(), True)
            elif until and until.year:  # "28 Dec – 3 Jan 2025" begins in 2024
                year = until.year - ((until.month or 12) < month)
            else:
                year = None
            before = _FROM_DAY.search(text[: match.start()]) if pattern is _DAY_MONTH else None
            if before and not last:
                day = min(day, int(before["d"]))
            if year:
                found = _build(match, year, month, day, clock)
            else:
                found = _nearest_year(match, month, day, now)
            if not found:
                continue
            if before:
                found = replace(found, start=before.start("d"))
            if until and last:
                year = until.year or int(found.iso[:4]) + ((until.month or 12) < month)
                final = _build(until.match, year, until.month or month, until.day, ambiguous=found.ambiguous)
                found = replace(final, start=found.start) if final else found
            return replace(found, end=until.match.end()) if until else found
    if match := _MONTH_YEAR.search(text):
        return ParsedDate(f"{match['y']}-{_MONTH_OF[match['mon'].lower()]:02}", match.start(), match.end())
    if (match := _NUMERIC.search(text)) and (found := _numeric(match)):
        return found
    return _relative(text, now)


def _ymd(match: re.Match[str]) -> tuple[int, int, int]:
    return int(match["y"]), int(match["m"]), int(match["d"])


@dataclass(frozen=True, slots=True)
class _RangeEnd:
    match: re.Match[str]
    day: int
    month: int | None
    year: int | None


def _up_to(text: str, end: int, dated: bool) -> _RangeEnd | None:
    """The "-3, 2024" after "May 1". After a full date a bare number is something else."""
    match = _UP_TO.match(text, len(text[:end].rstrip()))
    name = (match["before"] or match["after"] or "").rstrip(".").lower() if match else ""
    if not match or (dated and not name):
        return None
    year = int(match["y"]) if match["y"] else _century(int(match["yy"])) if match["yy"] else None
    return _RangeEnd(match, int(match["d"]), _MONTH_OF[name] if name else None, year)


def _short_year(text: str, match: re.Match[str]) -> tuple[int, re.Match[str]] | None:
    """The year of "1-May-24" and "May 1, '24", with the time of day behind it."""
    short = _SHORT_YEAR.match(text, match.end())
    hyphens = match.start("d") < match.start("mon") and text[match.end("d") : match.end("d") + 1] == "-"
    if not short or not (short["b"] or hyphens):
        return None
    clock = _CLOCK.match(text, short.end())
    return (_century(int(short["a"] or short["b"])), clock) if clock else None


def _century(year: int) -> int:
    return year + (2000 if year < 70 else 1900)


def _nearest_year(match: re.Match[str], month: int, day: int, now: datetime | None) -> ParsedDate | None:
    """ "Jan 5" with no year: the most recent one, or the coming one when it is close."""
    today = (now or datetime.now(UTC)).date()
    for year in (today.year + 1, today.year, today.year - 1):
        try:
            close = date(year, month, day) <= today + timedelta(days=120)
        except ValueError:
            continue
        if close:
            return _build(match, year, month, day, ambiguous=f"no year given, assumed {year}")
    return None


def _numeric(match: re.Match[str]) -> ParsedDate | None:
    first, second, year = int(match["a"]), int(match["b"]), int(match["y"])
    if year < 100:
        if match["sep"] == ".":
            pass
        elif len(match["a"]) == 1 and len(match["b"]) == 1:
            return None  # 1-2-34 is more often a code than a date
        year = _century(year)
    if first > 12 or match["sep"] == ".":
        return _build(match, year, second, first)
    if second > 12:
        return _build(match, year, first, second)
    note = "" if first == second else "day and month could be swapped"
    if match["sep"] == "/":
        return _build(match, year, first, second, ambiguous=note and f"{note}, read as month/day")
    return _build(match, year, second, first, ambiguous=note and f"{note}, read as day-month")


def _span_of(number: str, unit: str) -> timedelta:
    count, unit = int(number) if number.isdigit() else 1, unit.lower()
    if unit.startswith(("mo", "mes")):
        days = 30.44 * count
    elif unit.startswith(("y", "jahr", "an", "añ")):
        days = 365.25 * count
    elif unit.startswith(("w", "sem")):
        days = 7 * count
    elif unit.startswith(("d", "t", "j")):
        days = count
    elif unit.startswith(("h", "st")):
        days = count / 24
    else:
        days = count / 1440
    return timedelta(days=days)


def _relative(text: str, now: datetime | None) -> ParsedDate | None:
    current = now or datetime.now(UTC)
    if match := _AGO.search(text):
        when = current - _span_of(match["n"] or match["n2"], match["u"] or match["u2"])
        note = "older than this date" if match["plus"] else ""
        return ParsedDate(when.date().isoformat(), match.start(), match.end(), note, relative=True)
    if match := _WORDS.search(text):
        word = match["w"].lower()
        if word in ("hier", "morgen") and set(tokens(text)) - _DATE_NOISE - {word, "à", "um", "uhr"}:
            return None  # German for "here", as in "Hier klicken", and for "morning"
        shift = (
            -1
            if word in ("yesterday", "gestern", "hier", "ayer")
            else 1
            if word in ("tomorrow", "morgen")
            else 0
        )
        return ParsedDate(
            (current + timedelta(days=shift)).date().isoformat(), match.start(), match.end(), relative=True
        )
    return None


def _iso_value(text: str) -> ParsedDate | None:
    """A value that is nothing but an ISO month or an ISO date of an earlier century. In running text these could be codes."""
    if _ISO_MONTH.fullmatch(text):
        return ParsedDate(text, 0, len(text))
    if match := _ISO_OLD.fullmatch(text):
        return _build(match, int(match["y"]), int(match["m"]), int(match["d"]))
    return None


def _whole_value(text: str, now: datetime | None) -> ParsedDate | None:
    """Notations that only mean a date when nothing else is there."""
    end = len(text)
    if match := _DAY_MONTH_SHORT.fullmatch(text):
        return _build(match, _century(int(match["y"])), _MONTH_OF[match["mon"].lower()], int(match["d"]))
    if match := _MONTH_SHORT.fullmatch(text):
        month = f"{_century(int(match['y']))}-{_MONTH_OF[match['mon'].lower()]:02}"
        return ParsedDate(month, 0, end, "" if "'" in text or "’" in text else "read as month and year")
    if match := _MONTH_NUMBER.fullmatch(text):
        return ParsedDate(f"{match['y'] or match['y2']}-{int(match['m'] or match['m2']):02}", 0, end)
    if match := _QUARTER.fullmatch(text):
        month = int(match["q"] or match["q2"]) * 3 - 2
        return ParsedDate(
            f"{match['y'] or match['y2']}-{month:02}", 0, end, "a quarter, given by its first month"
        )
    if match := _WEEK.fullmatch(text):
        try:
            monday = date.fromisocalendar(int(match["y"] or match["y2"]), int(match["w"] or match["w2"]), 1)
        except ValueError:
            return None
        return ParsedDate(monday.isoformat(), 0, end, "a week, given by its Monday")
    if match := _AHEAD.fullmatch(text):
        when = (now or datetime.now(UTC)) + _span_of(match["n"], match["u"])
        return ParsedDate(when.date().isoformat(), 0, end, relative=True)
    return None


def is_date(text: str) -> bool:
    """The whole value is a date, apart from words such as "Posted"."""
    if not 2 < len(text) <= 80:
        return False
    if _iso_value(text.strip()):
        return True
    found = find_date(text)
    if not found:
        return False
    rest = tokens(text[: found.start]) + tokens(text[found.end :])
    return len([word for word in rest if word not in _DATE_NOISE and not word.isdigit()]) <= 1


@lru_cache(maxsize=2048)
def parse_date_slow(text: str) -> str | None:
    """dateparser covers languages and layouts the patterns above don't. Slow, so only for values that must be dates.

    It guesses when it can ("10-K 2024" is 10 October), so the text needs a day or a year and a word long enough for a month.
    """
    if (
        not 4 < len(text) <= 48
        or not re.search(r"\d", text)
        or not re.search(r"[^\W\d_]{3}|[年月일년월]", text)
    ):
        return None
    import dateparser

    for parts in (["day", "month", "year"], ["month", "year"]):
        settings = {"RETURN_AS_TIMEZONE_AWARE": False, "REQUIRE_PARTS": parts, "PARSERS": ["absolute-time"]}
        try:
            found = dateparser.parse(text, settings=settings)
        except Exception:  # third-party parser on hostile input
            return None
        if found and 1900 <= found.year <= 2100:
            if len(parts) == 2:
                return f"{found:%Y-%m}"
            return found.isoformat() if found.hour or found.minute else found.date().isoformat()
    return None


def parse_date(text: str, now: datetime | None = None, *, last: bool = False) -> ParsedDate | None:
    """Convert a value that is meant to be a date, including Unix timestamps. `last` asks for the end of a range."""
    text = clean(text, 200)
    if _UNIX.fullmatch(text):
        seconds = int(text[:10])
        if 315_532_800 <= seconds <= 4_102_444_800:  # 1980 to 2100
            return ParsedDate(datetime.fromtimestamp(seconds, UTC).isoformat(), 0, len(text))
    if re.fullmatch(r"(?:19|20)\d{6}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if found := _iso_value(text) or _whole_value(text, now) or find_date(text, now, last=last):
        return found
    slow = parse_date_slow(text)
    return ParsedDate(slow, 0, len(text)) if slow else None


# --------------------------------------------------------------------------- contact details

EMAIL = re.compile(
    r"(?<![\w.+-])[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@(?:[A-Za-z0-9-]{1,63}\.){1,5}(?:[A-Z]{2,24}|[A-Za-z][a-z]{1,23})(?![a-z\d_-])"
)  # the ending keeps to one case, for the "info@example.comPhone" of elements without a space between them
_PHONE = re.compile(r"(?<![\w.,$€£-])(?:\+|00|\()?\d[\d ()./\u00a0–-]{5,20}\d(?![\w$€£%])")
_IMAGE_NAME = re.compile(r"\.(?:png|jpe?g|gif|webp|svg)$", re.I)


def find_email(text: str) -> str | None:
    match = EMAIL.search(text[:20_000]) if "@" in text else None
    return match.group().lower() if match and not _IMAGE_NAME.search(match.group()) else None


def find_phone(text: str) -> str | None:
    for match in _PHONE.finditer(text[:20_000]):
        raw = match.group()
        digits = re.sub(r"\D", "", raw)
        if not 7 <= len(digits) <= 15 or _ISO.search(raw) or _NUMERIC.fullmatch(raw.strip()):
            continue
        if raw.startswith(("+", "00", "(", "0")) or re.search(r"\d[ ()./–-]\d", raw):
            return clean(raw)
    return None


def normalize_phone(text: str) -> str | None:
    text = re.sub(r"(?i)\s*(?:ext|x|durchwahl)\.?\s*\d{1,6}\s*$", "", text)
    text = text.replace("(0)", "")
    digits = re.sub(r"\D", "", text)
    if not 5 <= len(digits) <= 15 or is_date(text):
        return None
    if re.match(r"\D{0,20}\+", text):  # "tel:+1-212-555-0147", "(+49) 30 1234567"
        return "+" + digits
    return "+" + digits[2:] if digits.startswith("00") else digits


# --------------------------------------------------------------------------- jobs, places, ratings

_NUMBER_WORDS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_COUNT = r"(?:\d{1,2}(?:\.\d)?|one|two|three|four|five|six|seven|eight|nine|ten)"
_EXPERIENCE = re.compile(
    rf"(?P<lead>(?:at least|minimum(?: of)?|min\.?|over|more than|mindestens|mind\.|au moins|al menos)\s{{1,2}})?"
    rf"\b{_COUNT}\s?\+?(?:\s?(?:-|–|—|to|bis|or)\s?{_COUNT}\s?\+?)?\s?(?:\+\s?)?"
    r"(?:years?|yrs?|jahre?n?|ans|años)(?:['’]?)(?P<tail>[^.;:\n•|()]{0,140})",
    re.I,
)
_EXPERIENCE_WORD = re.compile(
    r"experience|erfahrung|expérience|experiencia|working (?:with|in|on|as)|in (?:a )?similar", re.I
)
_OWN_HISTORY = re.compile(
    r"\b(?:we have|we bring|we offer|we've|we’ve|our|company|founded|history|wir haben|team|ago|old|combined|collective|business|has|been|boasts?)\b|^\W*(?:with|for)\W*$",
    re.I,
)
_LEVEL = re.compile(
    r"\b(?:entry[- ]level|mid[- ]level|senior[- ]level|junior|no experience(?: required| necessary)?|berufseinsteiger)\b",
    re.I,
)


def find_experience(text: str) -> str | None:
    """A demand such as "3+ years of Python experience". Sentences about the company's own history don't count."""
    text = text[:60_000]
    for match in _EXPERIENCE.finditer(text):
        tail = match["tail"]
        before = re.split(r"[.;\n•|]", text[max(0, match.start() - 90) : match.start()])[-1]
        years = parse_number(match.group())
        if (
            (years or 0) > 20
            or _OWN_HISTORY.search(before)
            or re.match(r"\s*(?:ago|old|of (?:history|service|business))\b", tail, re.I)
        ):
            continue
        if _EXPERIENCE_WORD.search(tail) or _EXPERIENCE_WORD.search(before):
            phrase = clean(match.group(), 160).rstrip(" ,-–")
            return phrase
    return None


def is_experience(text: str) -> bool:
    if len(text) > 160:
        return False
    match = _EXPERIENCE.search(text)
    return bool(match and match.start() <= 25 and "ago" not in tokens(text)) or bool(
        _LEVEL.fullmatch(text.strip())
    )


_EMPLOYMENT = re.compile(
    r"(?:(?:permanent|regular|unbefristet|festanstellung|cdi|cdd|full[- ]?time|part[- ]?time|vollzeit|teilzeit|temps plein|temps partiel|tiempo completo|contract(?:or)?|temporary|temp|"
    r"freelance|intern(?:ship)?|apprentice(?:ship)?|seasonal|casual|werkstudent|working student|per diem|volunteer|fixed[- ]term)[\s,/&()+·-]{0,3}){1,4}(?:position|job|role|employee)?",
    re.I,
)
_REMOTE = re.compile(
    r"\b(?:remote|hybrid|on[- ]?site|work from home|wfh|anywhere|worldwide|télétravail|homeoffice|home office)\b",
    re.I,
)
_STATES = [
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DE",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
    "DC",
    "ON",
    "BC",
    "QC",
    "AB",
    "MB",
    "SK",
    "NS",
    "NB",
    "NL",
    "PE",
    "NSW",
    "VIC",
    "QLD",
    "TAS",
    "ACT",
    "UK",
    "USA",
    "US",
    "UAE",
    "EU",
    "EMEA",
    "APAC",
]
_PLACES = frozenset(
    p.strip()
    for p in """afghanistan,albania,algeria,argentina,armenia,australia,austria,bangladesh,belarus,belgium,bolivia,brazil,bulgaria,cambodia,cameroon,canada,chile,china,colombia,costa rica,croatia,cuba,cyprus,czech republic,czechia,denmark,ecuador,egypt,estonia,ethiopia,finland,france,georgia,germany,ghana,greece,guatemala,hong kong,hungary,iceland,india,indonesia,iran,iraq,ireland,israel,italy,jamaica,japan,jordan,kazakhstan,kenya,kuwait,latvia,lebanon,lithuania,luxembourg,malaysia,malta,mexico,moldova,morocco,nepal,netherlands,the netherlands,new zealand,nigeria,norway,oman,pakistan,panama,paraguay,peru,philippines,poland,portugal,puerto rico,qatar,romania,russia,saudi arabia,senegal,serbia,singapore,slovakia,slovenia,south africa,south korea,korea,spain,sri lanka,sweden,switzerland,taiwan,tanzania,thailand,tunisia,turkey,türkiye,uganda,ukraine,united arab emirates,united kingdom,great britain,england,scotland,wales,northern ireland,united states,united states of america,uruguay,uzbekistan,venezuela,vietnam,zambia,zimbabwe,europe,asia,africa,north america,south america,latin america,deutschland,österreich,schweiz,españa,italia,
alabama,alaska,arizona,arkansas,california,colorado,connecticut,delaware,florida,hawaii,idaho,illinois,indiana,iowa,kansas,kentucky,louisiana,maine,maryland,massachusetts,michigan,minnesota,mississippi,missouri,montana,nebraska,nevada,new hampshire,new jersey,new mexico,new york,north carolina,north dakota,ohio,oklahoma,oregon,pennsylvania,rhode island,south carolina,south dakota,tennessee,texas,utah,vermont,virginia,washington,west virginia,wisconsin,wyoming,ontario,quebec,british columbia,alberta,manitoba,nova scotia,new south wales,victoria,queensland,bavaria,bayern,catalonia,
amsterdam,ankara,antwerp,athens,atlanta,auckland,austin,baltimore,bangalore,bengaluru,bangkok,barcelona,basel,beijing,belfast,belgrade,berlin,bern,birmingham,bogota,bogotá,bologna,bonn,bordeaux,boston,boulder,brisbane,bristol,brno,brussels,bucharest,budapest,buenos aires,cairo,calgary,cambridge,cape town,cardiff,charlotte,chennai,chicago,cleveland,cologne,columbus,copenhagen,dallas,delhi,denver,detroit,dresden,dubai,dublin,düsseldorf,edinburgh,edmonton,eindhoven,frankfurt,gdansk,geneva,glasgow,gothenburg,graz,hamburg,hanoi,hanover,helsinki,ho chi minh city,houston,hyderabad,istanbul,jakarta,jerusalem,johannesburg,kraków,krakow,kuala lumpur,kyiv,lagos,las vegas,lausanne,leeds,leipzig,lille,lima,linz,lisbon,liverpool,ljubljana,london,los angeles,lyon,madrid,malmö,manchester,manila,marseille,melbourne,mexico city,miami,milan,minneapolis,montreal,moscow,mumbai,munich,münchen,nairobi,nantes,naples,nashville,new delhi,new york city,nice,nuremberg,osaka,oslo,ottawa,palo alto,paris,perth,philadelphia,phoenix,pittsburgh,porto,portland,prague,pune,raleigh,reykjavik,riga,rio de janeiro,rome,rotterdam,sacramento,salt lake city,san antonio,san diego,san francisco,san jose,santiago,seattle,seoul,shanghai,shenzhen,sofia,stockholm,stuttgart,sydney,são paulo,sao paulo,tallinn,tel aviv,the hague,tokyo,toronto,toulouse,turin,utrecht,valencia,vancouver,vienna,wien,vilnius,warsaw,washington dc,wroclaw,zagreb,zurich,zürich,köln,the hague""".replace("\n", "").split(",")
)  # fmt: skip
_CITY_STATE = re.compile(
    r"[A-Z][\w.'’ -]{1,40},\s?(?:"
    + "|".join(_STATES)
    + r")(?:\s\d{5}(?:-\d{4})?)?(?:,?\s(?:USA?|United States|Canada))?"
)
_PLACE_SPLIT = re.compile(r"\s*(?:,|/|;|\(|\)|\bor\b|\band\b|&|\+)\s*")
_PLACE_PARTS = re.compile(r"\s*[|·•]\s*|\s+[–—-]\s+")
_FILLER = re.compile(
    r"\b(?:remote|hybrid|on[- ]?site|only|within|or|in|based|fully|100%|greater|area|metro|multiple locations|anywhere|worldwide|home office|homeoffice)\b",
    re.I,
)


def is_employment_type(text: str) -> bool:
    return len(text) <= 60 and bool(_EMPLOYMENT.fullmatch(text.strip()))


def is_place(text: str) -> bool:
    """Looks like a location: "Berlin", "Austin, TX", "Remote (Europe)". Known names only, so "Acme" is not a place."""
    text = text.strip()
    if not 1 < len(text) <= 90 or any(mark in text for mark in "$€£?!@"):
        return False
    if _CITY_STATE.fullmatch(text):
        return True
    pieces = _PLACE_PARTS.split(text)
    if len(pieces) > 1:  # "Remote - US" is a place, "Acme - Berlin" is not
        return all(is_place(piece) for piece in pieces if piece)
    remote = bool(_REMOTE.search(text))
    parts = [p.strip(" .-") for p in _PLACE_SPLIT.split(_FILLER.sub(" ", text)) if p.strip(" .-")]
    if not parts:
        return remote
    known = sum(1 for part in parts if clean(part).lower() in _PLACES or part in _STATES)
    return known > 0 and known * 2 >= len(parts)


_CORPORATE = re.compile(
    r"\b(?:inc|llc|ltd|limited|gmbh|ag|se|corp|corporation|company|co|sa|sas|sarl|bv|nv|oy|ab|plc|kg|spa|srl|group|labs?|technologies|technology|systems|solutions|software|studios?|"
    r"partners|bank|holdings?|university|consulting|industries|foundation|institute|hospital|media|networks?|robotics|analytics|health|energy|capital|ventures|agency|works|digital|logistics|motors|airlines)\b\.?$",
    re.I,
)
_DEPARTMENTS = frozenset(
    [
        "engineering",
        "sales",
        "marketing",
        "product",
        "design",
        "operations",
        "finance",
        "human resources",
        "hr",
        "people",
        "legal",
        "support",
        "customer support",
        "customer success",
        "customer service",
        "data",
        "data science",
        "it",
        "information technology",
        "research",
        "security",
        "infrastructure",
        "administration",
        "accounting",
        "procurement",
        "manufacturing",
        "quality",
        "business development",
        "communications",
        "software engineering",
        "product management",
        "research and development",
        "r&d",
        "technology",
        "strategy",
        "general",
        "other",
        "education",
        "healthcare",
    ]
)


_TICKER = re.compile(r"[A-Z][A-Z0-9&]{0,11}(?:[.\-=:/][A-Z0-9]{1,6})?")
_NOT_TICKERS = frozenset(
    {"BUY", "SELL", "HOLD", "NEW", "ADD", "N", "NA", "USD", "INR", "EUR", "GBP", "LIVE", "OPEN", "CLOSED"}
)


def is_ticker(text: str) -> bool:
    """ "AAPL", "BRK.B", "M&M", "BTC-USD": what an exchange calls an instrument."""
    return _TICKER.fullmatch(text) is not None and text not in _NOT_TICKERS


def is_corporate(text: str) -> bool:
    return bool(_CORPORATE.search(text.strip())) and len(text) <= 80


def is_department(text: str) -> bool:
    return text.strip().lower() in _DEPARTMENTS


_RATING = re.compile(
    r"(?<![\d.,])(?P<v>\d{1,2}(?:[.,]\d{1,2})?)\s?(?:/|out of|of|von|sur|de)\s?(?P<max>5|10|100)(?:[.,]0)?(?!\d)(?:\s?stars?)?|(?P<v2>\d(?:[.,]\d{1,2})?)\s?(?:stars?|★|☆|⭐)",
    re.I,
)


def find_rating(text: str) -> float | None:
    """A score from "4.5 out of 5", "4/5", "4.5 stars" or "★★★★☆"."""
    text = text[:300]
    if match := _RATING.search(text):
        return _to_number(match["v"] or match["v2"])
    full = text.count("★") + text.count("⭐")
    return float(full) if 0 < full <= 5 and ("☆" in text or full == len(re.sub(r"\s", "", text))) else None


def rating_from_class(classes: str) -> float | None:
    """Star widgets keep the score in a class: "star-rating Three", "rating-4", "stars-45"."""
    lowered = classes.lower()
    if "star" not in lowered and "rating" not in lowered:
        return None
    for word in re.split(r"[\s_-]+", lowered[:200]):
        if word in _NUMBER_WORDS and _NUMBER_WORDS[word] <= 5:
            return float(_NUMBER_WORDS[word])
    if match := re.search(r"(?:star|rating)s?[-_]?(?P<n>[0-5](?:[._-]5)?|[1-4]5|50)(?![\w%])", lowered[:200]):
        value = float(match["n"].replace("_", ".").replace("-", "."))
        return value / 10 if value > 5 else value
    return None


_TRUE = frozenset(
    [
        "yes",
        "true",
        "1",
        "y",
        "on",
        "ja",
        "oui",
        "sí",
        "si",
        "available",
        "in_stock",
        "instock",
        "✓",
        "✔",
        "✅",
        "remote",
        "included",
    ]
) | {"in stock", "is available"}
_FALSE = frozenset(
    [
        "no",
        "false",
        "0",
        "n",
        "off",
        "nein",
        "non",
        "unavailable",
        "outofstock",
        "soldout",
        "discontinued",
        "✗",
        "✘",
        "❌",
        "onsite",
    ]
) | {"out of stock", "sold out", "not available", "on-site", "on site"}


_POSITIVE = (
    r"(?:in stock|en stock|auf lager|vorrätig|lieferbar|verfügbar|disponible|disponibile|available|availability|remote"
    r"|possible|allowed|offered|included|supported|yes|ja|oui|\d+ left)\b"
)
_NO = r"(?:\b(?:no|not|non|none|never|without|kein|keine|nicht|ohne|sans|pas|sin)\b|n[’']t\b|(?<![\d.,])0(?![\d.,]))"
_SAYS_NO = re.compile(
    rf"{_NO}(?:\W+\w+){{0,3}}?\W+(?:{_POSITIVE}|left\b)|\b(?:out of stock|sold out|unavailable|indisponible|discontinued|ausverkauft|vergriffen"
    r"|agotado|épuisé|rupture|esaurito)\b"
)
_SAYS_YES = re.compile(rf"\b{_POSITIVE}")
_SAYS_LATER = re.compile(r"\b(?:soon|back in|pre-?order|coming|notify|from \d|bald|ab \d|bientôt|pronto)\b")


def parse_boolean(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    text = clean(value, 200).lower().rsplit("schema.org/", 1)[-1].strip(" .!")
    text = re.sub(r"^[^:?]{1,40}[:?]\s*(?=\S)", "", text)  # "Remote: no"
    if text in _TRUE:
        return True
    if text in _FALSE or _SAYS_NO.search(text):
        return False
    if _SAYS_LATER.search(text):  # "Back in stock soon"
        return None
    return True if len(text) < 60 and _SAYS_YES.search(text) else None


_CTA = re.compile(
    r"(?:(?:apply|view|see|read|learn|show|find|get|buy|add|shop|click|more|continue|download|share|save|details?|book|order|sign|log|subscribe|jetzt|mehr|weiter|en savoir|ver|"
    r"next|prev|previous|back|close|open|load|submit|send|compare|quick)\b[\w '’&/+-]{0,30}?)[\s→»›>+.!…]{0,4}",
    re.I,
)  # fmt: skip
_CTA_END = frozenset(
    [
        "now",
        "more",
        "detail",
        "details",
        "job",
        "jobs",
        "product",
        "products",
        "cart",
        "basket",
        "wishlist",
        "here",
        "all",
        "reading",
        "article",
        "post",
        "apply",
        "listing",
        "info",
        "information",
        "page",
        "us",
        "it",
        "view",
        "up",
        "in",
        "out",
        "online",
        "back",
        "next",
        "previous",
        "full",
        "item",
        "this",
        "list",
        "shortlist",
        "favorite",
        "favorites",
        "favourite",
        "favourites",
        "bewerben",
        "erfahren",
        "lesen",
        "anzeigen",
        "plus",
        "posting",
        "opening",
        "offer",
        "deal",
        "event",
        "profile",
        "less",
        "for",
    ]
)


def is_call_to_action(text: str) -> bool:
    """Button text such as "Apply now" or "View details", never a title."""
    text = text.strip()
    if len(text) > 40 or not _CTA.fullmatch(text):
        return False
    words = tokens(text)
    return len(words) <= 1 or words[-1] in _CTA_END
