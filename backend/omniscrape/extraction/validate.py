"""Normalize records, point out problems, and recognise the same thing found twice.

Shape of normalized values, chosen so that a record reads well in a table and exports to flat columns:

* text: single spaces, no control characters; long fields keep line breaks
* number: int or float, whatever the separators were
* currency: the printed amount stays in the field ("£68,000 – £82,000 a year") and plain values are added beside it.
  Pay fields get `<field>_min`, `<field>_max`, `<field>_currency` and `<field>_period`; other amounts get
  `<field>_amount` and `<field>_currency` (plus `<field>_max` for a range). They are added only when the amount is clear,
  and never replace a field of the schema that already has a value.
* date: ISO 8601, a date or a timestamp, or YYYY-MM when no day was given; "3 days ago" is resolved against now
* url, image: absolute addresses; email: lower case; phone: digits with an optional leading +
* boolean: true or false; list: unique strings

Every schema field is present in the result, None when missing. Values that can't be what the field asks for become None
and are explained by an issue {field, code, message}. Codes: missing_required, wrong_type, unparsed_amount,
ambiguous_date, approximate_date, suspicious, truncated.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from omniscrape.contracts import SchemaSpec
from omniscrape.enums import FieldType
from omniscrape.extraction import values
from omniscrape.extraction.schema_match import FieldProfile, SchemaProfile, compile_schema, html_to_text
from omniscrape.extraction.text import (
    MAX_TEXT,
    absolute_url,
    clean,
    clean_block,
    scrub,
    shorten,
    tokens,
    unique,
)
from omniscrape.extraction.vocab import CONCEPTS
from omniscrape.jsonable import dumps

Issue = dict[str, str]
_LAKH = re.compile(r"\d\s?L$")
_LONG_LIMIT = 20_000
_EMPTY = frozenset(
    {
        "",
        "-",
        "--",
        "—",
        "–",
        "n/a",
        "na",
        "n.a.",
        "none",
        "null",
        "nil",
        "undefined",
        "unknown",
        "tbd",
        "tba",
        "nan",
        "not specified",
        "not available",
        "k.a.",
        "keine angabe",
        "...",
        "?",
    }
)
_DATE_KEYS = frozenset(
    ["date", "date_modified", "published", "updated", "created", "modified", "uploaded", "taken_at"]
)
_ERROR_TEXT = re.compile(
    r"^(?:404|403|500|error|page not found|access denied|just a moment|untitled)\b", re.I
)
_PAY = frozenset({"salary"})


def normalize_record(
    data: Mapping[str, Any], schema: SchemaSpec | None, *, source_url: str = "", now: datetime | None = None
) -> tuple[dict[str, Any], list[Issue]]:
    """Typed copy of a record and what is wrong with it. Normalizing twice changes nothing."""
    issues: list[Issue] = []
    profile = compile_schema(schema) if schema else None
    if profile is None or not any(fp.name in data for fp in profile.fields):
        return _normalize_generic(data, issues, source_url, now), issues
    out: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    for fp in profile.fields:
        raw = data.get(fp.name)
        # "Not available" is no value, but for a yes or no it is the answer
        answer = fp.spec.type is FieldType.BOOLEAN and values.parse_boolean(raw) is False
        value = _convert(fp, raw, issues, extra, source_url, now) if answer or not _is_empty(raw) else None
        if value in (None, "", []):
            value = None
            if fp.spec.required and not any(issue["field"] == fp.name for issue in issues):
                issues.append(_issue(fp.name, "missing_required", "This required field was not found"))
        out[fp.name] = value
    for key, value in data.items():
        if key not in out:
            out[key] = scrub(value, depth=6)
    for key, value in extra.items():
        if out.get(key) in (None, "", []):
            out[key] = value
    return out, issues


def _issue(field: str, code: str, message: str) -> Issue:
    return {"field": field, "code": code, "message": message}


def _is_empty(value: Any) -> bool:
    return (
        value is None
        or value == []
        or value == {}
        or (isinstance(value, str) and value.strip().lower() in _EMPTY)
    )


def _number(value: float) -> int | float | None:
    """Whole numbers as int. Nothing is rounded: above 2^53 a float no longer holds every digit, so it stays a float."""
    if isinstance(value, int):
        value = value if abs(value) < 1 << 63 else float(value) if abs(value) < 10**300 else math.inf
    elif value.is_integer() and abs(value) < 1 << 53:
        value = int(value)
    return value if math.isfinite(value) else None


def _convert(
    fp: FieldProfile, raw: Any, issues: list[Issue], extra: dict[str, Any], base: str, now: datetime | None
) -> Any:
    kind = fp.spec.type
    if kind is FieldType.LIST:
        return _list(raw)
    if isinstance(raw, list) and kind is not FieldType.TEXT:
        raw = next((item for item in raw if not _is_empty(item)), None)
    if isinstance(raw, (dict, list)):
        return (
            "; ".join(clean(item, 500) for item in raw if not isinstance(item, (dict, list)))
            if isinstance(raw, list)
            else scrub(raw, depth=5)
        )
    text = clean_block(html_to_text(raw) if isinstance(raw, str) and "<" in raw else raw, _LONG_LIMIT * 2)
    line = clean(text, _LONG_LIMIT)

    def wrong(expected: str) -> None:
        issues.append(_issue(fp.name, "wrong_type", f"Expected {expected}, found “{shorten(line)}”"))

    if kind is FieldType.CURRENCY:
        return _currency(fp, raw, line, issues, extra)
    if kind is FieldType.NUMBER:
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            number: float | None = _number(raw)
        else:
            number = values.find_rating(line) if fp.concept == "rating" else None
            number = number if number is not None else _quantity(fp, line, issues)
        if number is None:
            wrong("a number")
            return None
        if fp.concept == "rating" and not 0 <= number <= 100:
            issues.append(_issue(fp.name, "suspicious", f"{_number(number)} is unusual for a rating"))
        return _number(number)
    if kind is FieldType.DATE:
        found = values.parse_date(line, now, last=fp.concept in ("end_date", "deadline"))
        if not found:
            wrong("a date")
            return None
        if found.ambiguous:
            code = "approximate_date" if re.search("older|given by", found.ambiguous) else "ambiguous_date"
            issues.append(_issue(fp.name, code, f"“{shorten(line, 40)}”: {found.ambiguous}"))
        _check_date(fp, found.iso, issues, now)
        return found.iso
    if kind is FieldType.EMAIL:
        email = values.find_email(line)
        if not email:
            wrong("an email address")
        return email
    if kind is FieldType.PHONE:
        phone = values.normalize_phone(line)
        if not phone:
            wrong("a phone number")
        return phone
    if kind in (FieldType.URL, FieldType.IMAGE):
        link = absolute_url(line, base) if base or "://" in line else None
        if not link:
            wrong("a web address")
        return link
    if kind is FieldType.BOOLEAN:
        flag = values.parse_boolean(raw)
        if flag is None:
            wrong("yes or no")
        return flag
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return _number(raw) if fp.concept not in ("title", "sku", "id", "phone") else str(raw)
    return _text(fp, text, line, issues)


def _text(fp: FieldProfile, text: str, line: str, issues: list[Issue]) -> str:
    value = text if fp.long or len(line) > 300 else line
    if len(value) > _LONG_LIMIT:
        issues.append(_issue(fp.name, "truncated", f"Cut to {_LONG_LIMIT} characters"))
        value = value[:_LONG_LIMIT]
    if fp.concept == "title" and (_ERROR_TEXT.match(line) or values.is_call_to_action(line)):
        issues.append(_issue(fp.name, "suspicious", f"“{shorten(line, 60)}” does not look like a title"))
    elif fp.concept in ("company", "location") and len(line) > 150:
        issues.append(_issue(fp.name, "suspicious", f"Unusually long for {fp.name}"))
    elif "lorem ipsum" in line[:300].lower():
        issues.append(_issue(fp.name, "suspicious", "Placeholder text"))
    return value


# What the words of a field name say about its numbers. Lengths and weights: "2.5m" is no million. Things that are counted, and
# years: "(128)" is not minus 128. Accounts: there it is, and "5 m" is five million. Groups: their size is no length.
_MEASURED = frozenset(
    [
        "height", "width", "length", "depth", "distance", "altitude", "elevation", "diameter", "radius",
        "circumference", "perimeter", "thickness", "size", "area", "surface", "floor", "plot", "weight", "mass",
        "payload", "tonnage", "displacement", "wingspan", "draught", "höhe", "breite", "länge", "tiefe", "fläche",
        "größe", "gewicht", "hauteur", "largeur", "longueur", "profondeur", "poids", "superficie", "altura",
        "ancho", "largo", "peso", "altezza", "larghezza", "lunghezza", "hoogte", "breedte", "lengte",
    ]
)  # fmt: skip
_COUNTED = frozenset(
    [
        "count", "number", "review", "rating", "vote", "comment", "reply", "answer", "question", "like", "share",
        "follower", "subscriber", "member", "user", "customer", "view", "visitor", "download", "install", "sale",
        "unit", "item", "product", "article", "job", "stock", "quantity", "seat", "room", "bed", "page", "photo",
        "employee", "year", "age", "founded", "established", "released", "born", "runtime", "duration", "minute",
        "hour", "rank", "ranking", "position", "score", "point", "season", "episode", "chapter", "edition",
    ]
)  # fmt: skip
_ACCOUNTS = frozenset(
    [
        "revenue", "income", "profit", "loss", "earning", "eps", "ebitda", "ebit", "cash", "flow", "change",
        "return", "balance", "equity", "margin", "growth", "net", "gain", "variance", "amount", "expense", "cost",
        "tax", "interest", "debt", "asset", "liability", "deficit", "surplus", "difference", "adjustment",
        "depreciation", "amortization", "impairment", "provision", "charge", "operating", "budget", "funding",
        "capital", "turnover",
    ]
)  # fmt: skip
_GROUPS = frozenset(["company", "fund", "market", "team", "audience", "population", "people"])
_NEVER_NEGATIVE = frozenset(
    ["price", "old_price", "salary", "rating", "review_count", "volume", "average_volume"]
)
_REPORTED_PERIOD = re.compile(
    r"(?:^|_)(?:fy|q[1-4]|[1-4]q|h[12]|ttm|ltm|ytd)(?:_|\d|$)|(?:19|20)\d{2}"
)  # "fy_2023", "q4", "2023"


def _quantity(fp: FieldProfile, line: str, issues: list[Issue]) -> float | None:
    words = set(fp.words)
    known = fp.concept in CONCEPTS and CONCEPTS[fp.concept].kind in (FieldType.NUMBER, FieldType.CURRENCY)
    measured = bool(words & _MEASURED) and not (known or words & _GROUPS)
    counted = not measured and (bool(words & _COUNTED) or fp.concept in _NEVER_NEGATIVE)
    units = values.SPACED_UNITS
    if words & {"temperature", "kelvin"}:
        units = values.TEMPERATURE
    elif measured:
        units = values.LENGTH_OR_WEIGHT
    elif known or counted or words & (_GROUPS | _ACCOUNTS):
        units = None
    accounts = True if words & _ACCOUNTS or _REPORTED_PERIOD.search(fp.name.lower()) else None
    if accounts is None and (measured or counted):
        accounts = False
    number = values.parse_quantity(line, units=units, accounting=accounts)
    if accounts is not False and number and number > 0 and re.fullmatch(r"\([^()]*\)", line.strip()):
        issues.append(_issue(fp.name, "suspicious", f"{shorten(line, 40)} can also mean a negative number"))
    if number is not None and fp.concept in ("volume", "turnover", "market_cap") and _LAKH.search(line):
        return values.multiply(number, 1e5)  # "52.3L" on Indian markets. Anywhere else it would be litres
    return number


def _currency(fp: FieldProfile, raw: Any, line: str, issues: list[Issue], extra: dict[str, Any]) -> Any:
    positive = fp.concept in _NEVER_NEGATIVE
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        money: values.Money | None = values.Money(raw, raw, None, None, line, 0, len(line))
    else:
        money = values.find_money(line, accounting=not positive)
        if money is None:  # an amount without its currency
            bare = next(values.iter_money(line, "XXX", accounting=not positive), None)
            if bare and not (line[: bare.start] + line[bare.end :]).strip(" +"):
                money = replace(bare, currency=None)
    if money is None:
        issues.append(_issue(fp.name, "unparsed_amount", f"No amount in “{shorten(line, 60)}”"))
        return line
    name = fp.name
    if fp.concept in _PAY:
        extra[f"{name}_min"], extra[f"{name}_max"] = _number(money.low), _number(money.high)
        if re.match(r"up to|bis zu|max", line, re.I) and money.low == money.high:
            extra[f"{name}_min"] = None
    else:
        extra[f"{name}_amount"] = _number(money.low)
        if money.high > money.low:
            extra[f"{name}_max"] = _number(money.high)
    if money.currency:
        extra[f"{name}_currency"] = money.currency
    if money.period:
        extra[f"{name}_period"] = money.period
    for key in [key for key, value in extra.items() if value is None]:
        del extra[key]
    if money.low < 0 and positive:
        issues.append(_issue(name, "suspicious", "The amount is negative"))
    elif money.high > money.low * 20 and money.low > 0:
        issues.append(_issue(name, "suspicious", "The range is unusually wide"))
    elif fp.concept in _PAY and money.period == "year" and 0 < money.high < 1000:
        issues.append(_issue(name, "suspicious", "Unusually low for a yearly salary"))
    return line if isinstance(raw, str) else _number(raw)


def _check_date(fp: FieldProfile, iso: str, issues: list[Issue], now: datetime | None) -> None:
    today = (now or datetime.now(UTC)).date()
    try:
        day = datetime.fromisoformat(iso if len(iso) > 7 else f"{iso}-01").date()
    except ValueError:
        return
    if fp.concept in ("date_posted", "date_modified") and day > today + timedelta(days=2):
        issues.append(_issue(fp.name, "suspicious", f"{iso} is in the future"))
    elif fp.concept in ("date_posted", "date_modified", "deadline") and day.year < 1995:
        issues.append(_issue(fp.name, "suspicious", f"{iso} is unusually old"))


def _list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        parts: list[Any] = re.split(r"\s*(?:\n|;|\||•|·|,(?!\d))\s*", raw)
    else:
        parts = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    return unique(
        clean(part, 500) for part in parts if not isinstance(part, (dict, list)) and not _is_empty(part)
    )[:200]


def _normalize_generic(
    data: Mapping[str, Any], issues: list[Issue], base: str, now: datetime | None
) -> dict[str, Any]:
    """Records without a schema: safe values, ISO dates in date fields, absolute addresses."""
    out: dict[str, Any] = {}
    table = "_row" in data
    for key, value in data.items():
        name = clean(key, 200)
        if isinstance(value, str) and not table:
            if name in _DATE_KEYS and len(value) <= 80:
                found = values.parse_date(value, now)
                if found:
                    if found.ambiguous:
                        issues.append(
                            _issue(name, "ambiguous_date", f"“{shorten(value, 40)}”: {found.ambiguous}")
                        )
                    out[name] = found.iso
                    continue
            if name == "text":
                out[name] = clean_block(value, MAX_TEXT)
                continue
            if name == "url" and (link := absolute_url(value, base) if base or "://" in value else None):
                out[name] = link
                continue
        out[name] = scrub(value)
    return out


# --------------------------------------------------------------------------- identity


def _digest(*parts: Any) -> str:
    return hashlib.blake2b(
        "\x1f".join(str(part) for part in parts).encode("utf-8", "replace"), digest_size=16
    ).hexdigest()


def fingerprint(record_type: str, data: Mapping[str, Any]) -> str:
    """Hash of the type and the content. Case, spacing and empty fields don't matter, nor does where it was found."""
    keep = {"_table", "_row", "_type", "_format"}
    content = {
        key: _plain(value)
        for key, value in data.items()
        if (not key.startswith("_") or key in keep) and value not in (None, "", [], {})
    }
    return _digest(
        record_type,
        dumps(content, sort_keys=True).decode(),
    )


def _plain(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        return clean(value, MAX_TEXT).casefold()
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict) and depth < 8:
        return {str(key): _plain(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)) and depth < 8:
        return [_plain(item, depth + 1) for item in value]
    return str(value) if isinstance(value, int) and abs(value) >= 1 << 63 else value


def _url_key(url: Any) -> str | None:
    from omniscrape.net.urls import normalize_url, url_hash

    normal = normalize_url(url) if isinstance(url, str) and url.startswith(("http://", "https://")) else None
    return f"url:{url_hash(normal)}" if normal else None


def _name_words(value: Any) -> str:
    return " ".join(word for word in tokens(clean(value, 200)) if word not in _TITLE_NOISE)


_CODE_CONCEPTS = frozenset(["symbol", "sku", "id"])
_CODE_WORDS = frozenset(
    ["symbol", "ticker", "isin", "cusip", "cik", "sku", "asin", "gtin", "ean", "doi", "id"]
)


def _is_code(fp: FieldProfile | None) -> bool:
    return fp is not None and (fp.concept in _CODE_CONCEPTS or fp.name.rpartition("_")[2] in _CODE_WORDS)


def _identity_text(fp: FieldProfile, value: Any) -> str:
    """Names are compared by their words, codes letter by letter: KEY and KEYS are two companies."""
    return _code(value) if _is_code(fp) else _name_words(value)


def _code(value: Any) -> str:
    """BRK.B and BRK-B are the same share, written differently."""
    text = clean(value, 200).casefold()
    return re.sub(r"[\W_]+", "", text) or text


def _own_urls(data: Mapping[str, Any], profile: SchemaProfile | None) -> set[str]:
    names = ["_url", "url"]
    if profile:
        names += [
            fp.name for concept in ("url", "application_url") if (fp := profile.by_concept.get(concept))
        ]
    return {key for name in names if (key := _url_key(data.get(name)))}


def dedupe_keys(
    record_type: str, data: Mapping[str, Any], schema: SchemaSpec | None, source_url: str, is_detail: bool
) -> list[str]:
    """Keys under which the same thing can be found again. Two records that share a key are the same unless `conflicts`."""
    profile = compile_schema(schema) if schema and schema.entity == record_type else None
    content = f"fp:{fingerprint(record_type, data)}"
    if profile is None:
        return unique([*_generic_keys(record_type, data, source_url), content])
    keys: list[str] = []
    page = _url_key(source_url)
    keys += sorted(key for key in _own_urls(data, profile) if key != page or is_detail)
    if is_detail and page:
        keys.append(page)
    marked = [fp for fp in profile.fields if fp.spec.identity]
    # A day tells the rows of one price series apart. In another file, the same day is another series.
    only_date = bool(marked) and all(fp.kind is FieldType.DATE for fp in marked)
    if only_date:
        content = f"fp:{_digest(content, page)}"
    if marked:
        parts = [_identity_text(fp, data.get(fp.name)) for fp in marked]
        if only_date:
            parts.append(page or "page")
        if all(parts):
            keys.append(f"key:{_digest(record_type, *parts)}")
    for concept in ("sku", "id"):
        fp = profile.by_concept.get(concept)
        code = clean(data.get(fp.name), 100).casefold() if fp else ""
        if len(code) >= 4:
            keys.append(f"id:{_digest(record_type, code)}")
    title = profile.by_concept.get("title")
    name = _name_words(data.get(title.name)) if title else ""
    if name and not marked:
        partners = [
            fp
            for concept in (
                "company",
                "location",
                "brand",
                "author",
                "address",
                "start_date",
                "seller",
                "postal_code",
            )
            if (fp := profile.by_concept.get(concept))
        ]
        for fp in partners:
            other = _partner(fp, data.get(fp.name))
            if other:
                keys.append(f"key:{_digest(record_type, name, fp.concept, other)}")
        if not partners and len(name) >= 4:
            keys.append(f"key:{_digest(record_type, name)}")
    return unique([*keys, content])


def _partner(fp: FieldProfile, value: Any) -> str:
    if fp.concept == "location":
        cities, regions, _ = _place_parts(value)
        return "|".join(sorted(cities)) or "|".join(sorted(regions))
    if fp.concept in ("company", "brand", "seller"):
        return _company_words(value)
    return clean(value, 200).casefold()[:10] if fp.concept == "start_date" else _name_words(value)


def _generic_keys(record_type: str, data: Mapping[str, Any], source_url: str) -> list[str]:
    page = _url_key(source_url) or ""
    if record_type == "table_row":
        return []
    if record_type in ("image", "video", "audio"):
        key = _url_key(data.get("url"))
        return [f"{record_type[:3]}:{key[4:]}"] if key else []
    if record_type in ("comment", "review"):
        keys = [
            f"key:{_digest(record_type, _name_words(data.get('author')), clean(data.get('text'), 600).casefold())}"
        ]
        if data.get("id"):
            keys.append(f"id:{_digest(record_type, page, data['id'])}")
        return keys
    if record_type == "document":
        text = clean(data.get("text"), 20_000).casefold()
        return [
            *([page] if page else []),
            *([f"key:{_digest('document', text)}"] if len(text) >= 200 else []),
        ]
    keys = [key for name in ("url", "link", "guid", "_url") if (key := _url_key(data.get(name)))]
    if record_type == "article":
        keys += [page] if page else []
        name = _name_words(data.get("title"))
        if name and data.get("date"):
            keys.append(f"key:{_digest('article', name, clean(data['date'], 10))}")
    if record_type == "api_item":
        number = next(
            (
                data[name]
                for name in ("id", "_id", "uuid", "guid", "slug", "sku")
                if isinstance(data.get(name), (str, int)) and data[name] not in ("", 0)
            ),
            None,
        )
        if number is not None:
            keys = [f"id:{_digest('api_item', re.sub(r'[?#].*', '', source_url), number)}"]
    return keys


# --------------------------------------------------------------------------- comparing

_TITLE_NOISE = frozenset(["m", "f", "d", "w", "x", "div", "gn", "all", "gender", "the", "a", "an"])
_CORPORATE_NOISE = frozenset(
    [
        "inc",
        "llc",
        "ltd",
        "limited",
        "gmbh",
        "ag",
        "se",
        "corp",
        "corporation",
        "company",
        "co",
        "sa",
        "sas",
        "sarl",
        "bv",
        "nv",
        "oy",
        "ab",
        "plc",
        "kg",
        "spa",
        "srl",
        "group",
        "holding",
        "holdings",
        "the",
    ]
)
_PLACE_NOISE = re.compile(
    r"\b(?:remote|hybrid|on[- ]?site|home[- ]?office|office|headquarters|hq|only|within|based|greater|area|metro|region|flexible|fully|partly|city|100%)\b|(?-i:\b(?:or|and|in|of)\b)",
    re.I,
)
_SAME_REGION = {
    "uk": "gb",
    "united kingdom": "gb",
    "great britain": "gb",
    "usa": "us",
    "united states": "us",
    "united states of america": "us",
    "u.s.": "us",
    "germany": "de",
    "deutschland": "de",
    "france": "fr",
    "spain": "es",
    "italy": "it",
    "netherlands": "nl",
    "the netherlands": "nl",
    "austria": "at",
    "switzerland": "ch",
    "poland": "pl",
    "ireland": "ie",
    "canada": "ca",
    "australia": "au",
    "india": "in",
    "sweden": "se",
    "denmark": "dk",
    "norway": "no",
    "finland": "fi",
    "portugal": "pt",
    "belgium": "be",
    "japan": "jp",
    "brazil": "br",
    "singapore": "sg",
}
_COUNTRY_WORDS = frozenset(_SAME_REGION) | {
    "europe",
    "asia",
    "worldwide",
    "anywhere",
    "emea",
    "apac",
    "eu",
    "north america",
    "latin america",
}


def _place_parts(value: Any) -> tuple[set[str], set[str], bool]:
    """(towns, two-letter regions and countries, remote?) named in a location."""
    text = clean(value if not isinstance(value, list) else "; ".join(map(str, value)), 300)
    remote = bool(re.search(r"\bremote|home[- ]?office|anywhere|worldwide\b", text, re.I))
    cities: set[str] = set()
    regions: set[str] = set()
    for piece in re.split(r"[,;/()|·•]|\s[-–—]\s", text):
        part = clean(_PLACE_NOISE.sub(" ", piece)).strip(" .-")
        lowered = part.casefold()
        if not part or part.isdigit():
            continue
        if lowered in _COUNTRY_WORDS or (len(part) <= 3 and part.isupper()):
            regions.add(_SAME_REGION.get(lowered, lowered))
        else:
            cities.add(lowered)
    return cities, regions, remote


def _places_differ(left: Any, right: Any) -> bool:
    a, a_regions, a_remote = _place_parts(left)
    b, b_regions, b_remote = _place_parts(right)
    if a and b:
        near = any(x == y or f" {x} " in f" {y} " or f" {y} " in f" {x} " for x in a for y in b)
        return not near or bool(a_regions and b_regions and not a_regions & b_regions)
    if bool(a) != bool(b):  # "Remote" against "Berlin" differ, "Germany" against "Berlin, Germany" don't
        named, vague = (a_regions, b_regions) if a else (b_regions, a_regions)
        vague_remote, named_remote = (b_remote, a_remote) if a else (a_remote, b_remote)
        return (vague_remote and not named_remote) or bool(named and vague and not named & vague)
    return bool(a_regions and b_regions and not a_regions & b_regions)


def _company_words(value: Any) -> str:
    words = [word for word in tokens(clean(value, 200)) if word not in _CORPORATE_NOISE]
    return " ".join(words) or _name_words(value)


def _titles_differ(left: Any, right: Any, *, same_page: bool) -> bool:
    first, second = _name_words(left), _name_words(right)
    if first == second or not first or not second:
        return False
    for short, long in ((clean(left), clean(right)), (clean(right), clean(left))):
        if short.endswith(("…", "...")) and long.casefold().startswith(
            short.rstrip("….").strip().casefold()[:60]
        ):
            return False
    if not same_page:
        return True
    a, b = set(first.split()), set(second.split())
    return len(a & b) < 0.5 * min(len(a), len(b))


def _money_range(value: Any) -> tuple[float, float, str | None, str | None] | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value), float(value), None, None
    text = clean(value, 200)
    money = values.find_money(text)
    if money:
        return money.low, money.high, money.currency, money.period
    number = values.parse_quantity(text, accounting=None)
    return (number, number, None, None) if number is not None else None


def _amounts_differ(left: Any, right: Any) -> bool:
    a, b = _money_range(left), _money_range(right)
    if not a or not b or (a[3] and b[3] and a[3] != b[3]):
        return False
    if a[2] and b[2] and a[2] != b[2]:
        return True
    return a[0] > b[1] * 1.001 or b[0] > a[1] * 1.001


def _values_differ(fp: FieldProfile | None, left: Any, right: Any, *, same_page: bool) -> bool:
    concept = fp.concept if fp else None
    if concept == "title":
        return _titles_differ(left, right, same_page=same_page)
    if fp and _is_code(fp):
        return _code(left) != _code(right)
    if concept in ("location", "city"):
        return _places_differ(left, right)
    if concept in ("company", "brand", "seller", "author"):
        a, b = set(_company_words(left).split()), set(_company_words(right).split())
        return bool(a and b) and not (a <= b or b <= a)
    if fp and fp.kind is FieldType.CURRENCY:
        return _amounts_differ(left, right)
    if fp and fp.kind is FieldType.DATE:
        return clean(left, 40)[:7] != clean(right, 40)[:7] or (
            len(clean(left)) > 7 and len(clean(right)) > 7 and clean(left, 40)[:10] != clean(right, 40)[:10]
        )
    if fp and fp.kind is FieldType.URL:
        return _url_key(left) != _url_key(right)
    a, b = _name_words(left), _name_words(right)
    return a != b and bool(a and b) and not (len(a) > 12 and len(b) > 12 and (a in b or b in a))


_DECISIVE = frozenset(
    [
        "title",
        "company",
        "location",
        "city",
        "symbol",
        "sku",
        "id",
        "brand",
        "price",
        "salary",
        "employment_type",
        "start_date",
        "address",
        "postal_code",
        "author",
        "seller",
    ]
)
_DECISIVE_ON_SAME_PAGE = frozenset(["title", "location", "city"])


# Where every row is its own entry, unlike a page that shows the same product twice.
_ROW_METHODS = frozenset(["csv", "tsv", "xlsx", "api_json"])


def separate_rows(key: str, method: str, other_method: str, url: str, other_url: str) -> bool:
    """Two rows of one file whose content happens to be equal, with nothing that identifies them."""
    return key.startswith("fp:") and method == other_method and method in _ROW_METHODS and url == other_url


def conflicts(a: Mapping[str, Any], b: Mapping[str, Any], schema: SchemaSpec | None) -> bool:
    """Whether two records contradict each other in something that tells things apart: name, company, place, price, code.

    Records that point at the same page may word their title or price differently, so only a clearly different title or
    place keeps them apart. A missing value never conflicts.
    """
    if a.get("_row") != b.get("_row") or a.get("_table") != b.get("_table"):
        return True
    profile = compile_schema(schema) if schema else None
    if profile is None or not any(fp.name in a or fp.name in b for fp in profile.fields):
        left, right = a.get("title") or a.get("name"), b.get("title") or b.get("name")
        same = bool(_own_urls(a, None) & _own_urls(b, None))
        return not _is_empty(left) and not _is_empty(right) and _titles_differ(left, right, same_page=same)
    same_page = bool(_own_urls(a, profile) & _own_urls(b, profile))
    decisive = _DECISIVE_ON_SAME_PAGE if same_page else _DECISIVE
    for fp in profile.fields:
        left, right = a.get(fp.name), b.get(fp.name)
        if _is_empty(left) or _is_empty(right):
            continue
        if (
            fp.spec.identity or (fp.concept in decisive and not fp.ident.owner and not fp.ident.rest)
        ) and _values_differ(fp, left, right, same_page=same_page):
            return True
    return False


def is_page_of(source_url: str, data: Mapping[str, Any], schema: SchemaSpec | None) -> bool:
    """Whether a list entry or feed item links to exactly this page. Then the page is about the same thing, whatever its title."""
    page = _url_key(source_url)
    profile = compile_schema(schema) if schema else None
    return page is not None and page in _own_urls(data, profile)


def merge(primary: Mapping[str, Any], other: Mapping[str, Any]) -> dict[str, Any]:
    """`primary` with its gaps filled from `other`. Pass the detail page's record as primary when there is one.

    One value counts as a gap: a link that only repeats the item's own page (`_url`), which a list uses for a field such as
    application_url when it shows no better link. A different link from the other record replaces it.
    """
    out = dict(primary)
    own = {_url_key(record.get("_url")) for record in (primary, other)} - {None}
    for key, value in other.items():
        if _is_empty(value):
            continue
        current = out.get(key)
        if _is_empty(current) or (
            own
            and not key.startswith("_")
            and key != "url"
            and isinstance(current, str)
            and isinstance(value, str)
            and _url_key(current) in own
            and (found := _url_key(value))
            and found not in own
        ):
            out[key] = value
    return out
