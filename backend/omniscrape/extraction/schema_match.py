"""Match what a page calls things with the fields a person asked for, and judge whether a set of matches is a record.

`compile_schema` turns a SchemaSpec into field profiles. `match` compares a profile with a label, class or key.
`fit` turns raw text into a value that suits the field, or refuses it. `judge` decides whether the fields found add up to
a record and how sure we are.

Confidence is the weighted share of the requested fields that were found, each counted by how strong its evidence was.
Missing required fields count in full, missing optional ones a little. 0.9 means nearly everything was labelled by the
page itself; around 0.5 means fields were inferred from value types and position.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from omniscrape.contracts import FieldSpec, SchemaSpec
from omniscrape.enums import FieldType
from omniscrape.extraction import values
from omniscrape.extraction.text import absolute_url, clean, clean_block, scrub, tokens
from omniscrape.extraction.vocab import (
    CONCEPTS,
    Ident,
    core_words,
    families_match,
    family_of,
    family_of_words,
    identify,
    nearness,
)

_SHORT_CONCEPTS = frozenset(
    [
        "company",
        "author",
        "brand",
        "seller",
        "contact",
        "location",
        "city",
        "country",
        "region",
        "employment_type",
        "department",
        "category",
        "availability",
        "status",
        "language",
        "sku",
        "id",
        "currency",
        "job_title",
    ]
)
_TAG = re.compile(r"<[a-zA-Z/!][^<>]{0,2000}>")
_BLOCK_TAG = re.compile(r"<(?:br|/p|/div|/li|/h[1-6]|/tr|/ul|/ol)\b[^<>]{0,300}>", re.I)
_LABEL_TEXT = re.compile(r"^\s*([^\W\d_][^:：\n]{0,38}?)\s?[:：](?!//)\s*(\S.*)$", re.S)
_LIST_SPLIT = re.compile(r"\s*(?:\n|,|;|·|•|\|)\s*")
_NO_AMOUNT = re.compile(
    r"\b(?:competitive|negotiable|free|on request|auf anfrage|call|contact|varies|unpaid|market|doe|depending|commensurate|gratis|kostenlos|sold out)\b",
    re.I,
)


@dataclass(frozen=True, slots=True)
class FieldProfile:
    spec: FieldSpec
    words: tuple[str, ...]
    core: tuple[str, ...]
    ident: Ident
    kind: FieldType  # the kind of value to look for; the declared type decides unless it is plain text
    generic: bool
    long: bool

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def concept(self) -> str | None:
        return self.ident.concept


@dataclass(frozen=True)
class SchemaProfile:
    spec: SchemaSpec
    family: str | None
    fields: tuple[FieldProfile, ...]
    by_concept: Mapping[str, FieldProfile] = field(default_factory=dict)

    @property
    def specific(self) -> list[FieldProfile]:
        return [f for f in self.fields if not f.generic]


def compile_schema(schema: SchemaSpec) -> SchemaProfile:
    return _compile(schema.model_dump_json())


@lru_cache(maxsize=256)
def _compile(raw: str) -> SchemaProfile:
    schema = SchemaSpec.model_validate_json(raw)
    names = [tokens(f.name) for f in schema.fields]
    family = family_of(schema.entity)
    if family is None:
        family = next((found for words in names if (found := family_of_words(words))), None)
    profiles = tuple(_profile(spec, words, family) for spec, words in zip(schema.fields, names, strict=True))
    by_concept: dict[str, FieldProfile] = {}
    for profile in profiles:
        if profile.concept and not profile.ident.owner:
            by_concept.setdefault(profile.concept, profile)
    return SchemaProfile(schema, family, profiles, by_concept)


def _profile(spec: FieldSpec, words: tuple[str, ...], family: str | None) -> FieldProfile:
    core = core_words(words)
    ident = identify(words, family)
    if ident.concept is None or ident.rest:
        shorter = identify(core, family)
        if shorter.concept and (ident.concept is None or len(shorter.rest) < len(ident.rest)):
            ident = shorter
    if ident.concept is None and spec.description:
        hint = identify(core_words(tokens(spec.description))[:9], family)
        if hint.concept and not hint.rest:
            ident = Ident(words, hint.concept, hint.owner)
    if ident.concept is None:
        by_type = {FieldType.EMAIL: "email", FieldType.PHONE: "phone", FieldType.IMAGE: "image"}.get(
            spec.type
        )
        if by_type and len(core) == 1:
            ident = Ident(words, by_type, None, core)
    concept = CONCEPTS.get(ident.concept or "")
    kind = spec.type
    if kind is FieldType.TEXT and concept:
        kind = concept.kind
    generic = bool(concept and concept.generic and not ident.owner)
    return FieldProfile(spec, words, core, ident, kind, generic, bool(concept and concept.long))


# --------------------------------------------------------------------------- comparing names


def match(profile: FieldProfile, ident: Ident) -> float:
    """How well a name found on the page fits the field, 0 to 1."""
    if not ident.words:
        return 0.0
    if ident.words == profile.words or ident.words == profile.core:
        return 1.0
    if profile.concept and ident.concept:
        score = nearness(profile.concept, ident.concept)
        if not score:
            return 0.0
        if ident.owner != profile.ident.owner:
            score *= 0.2 if ident.owner else 0.35
        if any(word not in ident.words for word in profile.ident.rest):
            score *= 0.4
        return min(score, 0.98) * 0.85 ** min(4, sum(1 for word in ident.rest if word not in profile.words))
    if profile.concept and not profile.ident.rest:
        return 0.0
    # Words nobody listed: compare them literally.
    wanted, found = set(profile.core), set(ident.words)
    shared = wanted & found
    if not shared:
        return 0.0
    if shared == wanted:
        return 0.95 * 0.88 ** min(
            4, len([w for w in ident.rest if w not in wanted]) + (1 if ident.concept else 0)
        )
    if profile.core[0] in shared and len(shared) * 2 >= len(wanted):
        return 0.55
    return 0.0


def match_label(profile: SchemaProfile, fp: FieldProfile, label: str) -> float:
    words = tokens(label)
    return match(fp, identify(words, profile.family)) if 0 < len(words) <= 9 else 0.0


@lru_cache(maxsize=8192)
def _known_label(words: tuple[str, ...], family: str | None) -> bool:
    ident = identify(words, family)
    return ident.concept is not None and not ident.rest


def is_known_label(profile: SchemaProfile, text: str) -> bool:
    """The text is a field label by itself, such as "Location" or one of the requested field names."""
    if not 1 < len(text) <= 40:
        return False
    words = tokens(text)
    if not words or len(words) > 5:
        return False
    return _known_label(words, profile.family) or any(words in (fp.words, fp.core) for fp in profile.fields)


def split_label(text: str) -> tuple[str, str] | None:
    """ "Location: Berlin" -> ("Location", "Berlin")."""
    found = _LABEL_TEXT.match(text[:4000])
    if not found or len(found[1].split()) > 5:
        return None
    return found[1].strip(), found[2].strip()


def map_headers(
    headers: Sequence[str], profile: SchemaProfile, minimum: float = 0.5
) -> dict[str, tuple[int, float]]:
    """Assign table columns to fields: field name -> (column, score). Each column serves one field."""
    scored = [
        (score, -index, fp.name)
        for index, header in enumerate(headers)
        for fp in profile.fields
        if (score := match_label(profile, fp, header)) >= minimum
    ]
    chosen: dict[str, tuple[int, float]] = {}
    used: set[int] = set()
    for score, negative, name in sorted(scored, key=lambda item: (-item[0], -item[1])):
        if name not in chosen and -negative not in used:
            chosen[name] = (-negative, score)
            used.add(-negative)
    return chosen


# --------------------------------------------------------------------------- values


# These sit inside a word or a sentence: 34<sup>th</sup>, <b>Mumbai</b>.
_INLINE_TAG = re.compile(
    r"</?(?:a|abbr|b|big|bdi|cite|code|em|font|i|ins|mark|q|s|small|span|strong|sub|sup|time|u|wbr)\b[^>]*>",
    re.I,
)


def html_to_text(value: str, limit: int = 20_000) -> str:
    """Plain text of a value that may contain markup or entities."""
    value = value[: limit * 4]
    if "&" in value:
        value = html.unescape(value)
    if "<" in value and _TAG.search(value):
        value = _TAG.sub(" ", _BLOCK_TAG.sub("\n", _INLINE_TAG.sub("", value)))
    return clean_block(value, limit)


# Numbers with a public format. A shop's own article number isn't one, although both identify a product.
_CODES = {
    "isbn": re.compile(r"(?:97[89])?\d{9}[\dX]", re.I),
    "isbn13": re.compile(r"97[89]\d{10}"),
    "ean": re.compile(r"\d{8}|\d{13,14}"),
    "gtin": re.compile(r"\d{8}|\d{12,14}"),
    "gtin13": re.compile(r"\d{13}"),
    "upc": re.compile(r"\d{12}"),
}


def fit(fp: FieldProfile, raw: Any, base: str = "", *, labelled: bool = False) -> Any:
    """The value for this field, or None when the raw text can't be one. `labelled` means the page named it itself."""
    if raw is None or raw in ("", "null", "NULL") or raw == []:
        return None
    if fp.concept == "sku" and fp.words[-1] in _CODES and not isinstance(raw, list):
        code = re.sub(r"^\s*(?:isbn|ean|gtin|upc)?(?:[-\s]?1[034])?\s*:?\s*|[\s-]", "", str(raw), flags=re.I)
        return code if _CODES[fp.words[-1]].fullmatch(code) else None
    if isinstance(raw, bool):
        return raw if fp.kind in (FieldType.BOOLEAN, FieldType.TEXT) else None
    if isinstance(raw, list):
        if fp.kind is FieldType.LIST or fp.spec.type is FieldType.LIST:
            return [
                item for item in (clean(i, 300) for i in raw if not isinstance(i, (dict, list))) if item
            ] or None
        found = [
            value for item in raw[:20] if (value := fit(fp, item, base, labelled=labelled)) not in (None, "")
        ]
        if not found:
            return None
        if fp.kind in (FieldType.TEXT,) and all(isinstance(v, str) for v in found):
            return clean("; ".join(dict.fromkeys(found)), 2000)
        return found[0]
    if isinstance(raw, (int, float)):
        return _fit_number(fp, raw)
    text = html_to_text(str(raw))
    if not text:
        return None
    line = clean(text)
    handler = _FITTERS.get(fp.kind)
    if handler:
        return handler(fp, line, base, labelled)
    if fp.kind is FieldType.LIST:
        items = [clean(part, 200) for part in _LIST_SPLIT.split(text)]
        items = [item for item in items if item]
        return items if items and len(items) <= 60 and max(map(len, items)) <= 120 else None
    return _fit_text(fp, text, line, labelled)


def _fit_number(fp: FieldProfile, raw: float) -> Any:
    if fp.kind in (FieldType.NUMBER, FieldType.CURRENCY):
        return raw
    if fp.kind is FieldType.DATE:
        return str(int(raw)) if values.parse_date(str(int(raw))) else None
    if fp.kind is FieldType.BOOLEAN:
        return bool(raw) if raw in (0, 1) else None
    if fp.kind in (FieldType.URL, FieldType.IMAGE, FieldType.EMAIL, FieldType.LIST):
        return None
    if fp.kind is FieldType.PHONE:
        return str(raw)
    return None if fp.concept in ("title", "company", "location", "author", "description") else raw


def _fit_url(fp: FieldProfile, text: str, base: str, labelled: bool) -> str | None:
    if " " in text or (
        not labelled and not re.match(r"(?:https?:)?/|\.{0,2}/|[?\w-]+(?:/|\.html?|\?|$)", text)
    ):
        return None
    if (
        not text.startswith(("http:", "https:", "/", ".", "?"))
        and re.match(r"(?:www\.)?[\w-]+(?:\.[\w-]+)*\.[a-z]{2,10}(?:/|$)", text, re.I)
        and fp.concept == "website"
    ):
        text = f"https://{text}"
    return absolute_url(text, base) if base or "://" in text else None


def _fit_email(fp: FieldProfile, text: str, base: str, labelled: bool) -> str | None:
    return values.find_email(text)


def _fit_phone(fp: FieldProfile, text: str, base: str, labelled: bool) -> str | None:
    found = values.find_phone(text)
    if found or not labelled or len(text) > 40:
        return found
    return text if 5 <= len(re.sub(r"\D", "", text)) <= 15 and not values.is_date(text) else None


def _fit_date(fp: FieldProfile, text: str, base: str, labelled: bool) -> str | None:
    if pair := split_label(text):
        text = pair[1]
    if values.is_date(text):
        return text
    if not labelled or len(text) > 200:
        return None
    if found := values.find_date(text):
        return text if len(text) <= 60 else text[found.start : found.end]
    return text if values.parse_date(text) else None


def _fit_currency(fp: FieldProfile, text: str, base: str, labelled: bool) -> str | None:
    if pair := split_label(text):
        text = pair[1]
    money = values.find_money(text)
    if money:
        around = len(tokens(text[: money.start])) + len(tokens(text[money.end :]))
        if around == 0 or (labelled and around <= 12 and fp.concept == "salary" and len(text) <= 90):
            return text
        return (
            values.money_display(text, money)
            if (labelled and len(text) <= 1000) or values.is_money(text)
            else None
        )
    if not labelled or len(text) > 60:
        return None
    return (
        text
        if re.search(r"\d", text) and len(tokens(text)) <= 6 and not values.is_date(text)
        else text
        if _NO_AMOUNT.search(text)
        else None
    )


def _fit_plain_number(fp: FieldProfile, text: str, base: str, labelled: bool) -> Any:
    if fp.concept == "rating":
        rating = values.find_rating(text)
        if rating is None and re.fullmatch(r"\d{1,3}(?:[.,]\d{1,2})?", text):
            rating = values.parse_number(text)
        if rating is not None:
            return rating
    if len(text) > 60 or not re.search(r"\d", text):
        return None
    letters = [word for word in tokens(text) if not word[0].isdigit()]
    return text if len(letters) <= (5 if labelled else 2) and not values.is_date(text) else None


def _fit_boolean(fp: FieldProfile, text: str, base: str, labelled: bool) -> Any:
    found = values.parse_boolean(text)
    if found is not None:
        return found
    if fp.concept == "remote" and re.search(r"\bhybrid\b", text, re.I) and len(text) < 60:
        return False
    return True if labelled and set(tokens(text)) & set(fp.core) and len(text) <= 40 else None


_FITTERS = {
    FieldType.URL: _fit_url, FieldType.IMAGE: _fit_url, FieldType.EMAIL: _fit_email, FieldType.PHONE: _fit_phone, FieldType.DATE: _fit_date,
    FieldType.CURRENCY: _fit_currency, FieldType.NUMBER: _fit_plain_number, FieldType.BOOLEAN: _fit_boolean,
}  # fmt: skip
_PREFIX = {
    "author": re.compile(r"^(?:(?:written|posted|published|reviewed|words)\s)?(?:by|von|par|por)\s+", re.I),
    "company": re.compile(r"^(?:at|bei|chez|en)\s+(?=[A-Z0-9])", re.I),
    "location": re.compile(r"^(?:in|based in|located in)\s+(?=[A-Z])", re.I),
    "brand": re.compile(r"^(?:by|visit the|brand)\s+(?=[A-Z])", re.I),
    "seller": re.compile(r"^(?:sold by|by|from)\s+(?=[A-Z])", re.I),
}


_CONNECTORS = frozenset(
    {
        "by",
        "on",
        "in",
        "at",
        "from",
        "to",
        "of",
        "and",
        "or",
        "the",
        "posted",
        "published",
        "updated",
        "von",
        "par",
        "por",
        "tags",
        "share",
    }
)


def _fit_text(fp: FieldProfile, text: str, line: str, labelled: bool) -> Any:
    concept = fp.concept
    if fp.long:
        return text if len(line) > 1 and not values.is_call_to_action(line) else None
    pair = split_label(line)
    if pair and concept != "title" and match(fp, identify(tokens(pair[0]))) >= 0.5:
        line = pair[1]
    if concept in _PREFIX:
        line = _PREFIX[concept].sub("", line)
    if concept in ("availability", "employment_type"):
        line = _enum_text(line)
    line = line.strip(" ,;|·•–—-").strip()
    if not any(c.isalnum() for c in line):
        return None
    if concept == "title":
        ok = (
            len(line) <= 300
            and line.lower() not in _CONNECTORS
            and not values.is_call_to_action(line)
            and not values.is_money(line)
            and not values.is_date(line)
        )
        return line if ok and (len(line) > 1) else None
    if concept in _SHORT_CONCEPTS:
        if len(line) > (200 if concept == "location" else 120) or values.is_call_to_action(line):
            return None
        if concept in ("company", "author", "brand", "seller", "location", "department", "contact"):
            if (
                not any(c.isalpha() for c in line)
                or values.is_money(line)
                or line.startswith(("http:", "https:"))
            ):
                return None
            if values.is_date(line) or (concept != "department" and values.is_employment_type(line)):
                return None
        if concept in ("company", "author", "brand", "seller", "contact") and len(line.split()) > 12:
            return None
        return line
    if concept == "experience" and len(line) > 200:
        return values.find_experience(text) or None
    return line if len(line) <= (2000 if labelled else 300) else None


# --------------------------------------------------------------------------- judging


@dataclass(slots=True)
class Found:
    """A value for one field and how good the evidence for it is."""

    value: Any
    score: float


# Words that name a kind of record but are just as common as names for boxes on a page.
_VAGUE = frozenset(
    [
        "item",
        "card",
        "place",
        "listing",
        "entry",
        "deal",
        "offer",
        "good",
        "profile",
        "brand",
        "agency",
        "contact",
        "member",
        "index",
        "position",
        "symbol",
        "instrument",
        "security",
        "rating",
    ]
)


def is_another_kind(profile: SchemaProfile, *names: str) -> bool:
    """The page says what these are, and it isn't what was asked for: class="product-card" when the request is for jobs."""
    if profile.family is None:
        return False
    words = {word for name in names for word in tokens(name)} - _VAGUE
    families = {family for word in words if (family := family_of(word))}
    return bool(families) and not any(families_match(family, profile.family) for family in families)


def strong_fields(profile: SchemaProfile, found: Mapping[str, float]) -> int:
    """How many fields that only this kind of record has were found with clear evidence."""
    return sum(1 for fp in profile.specific if fp.kind is not FieldType.URL and found.get(fp.name, 0) >= 0.7)


def judge(profile: SchemaProfile, found: Mapping[str, float], *, strict: bool = False) -> float:
    """Confidence that these fields form one record, or 0 when they don't. `strict` is for pages with one record."""
    total = len(profile.fields)
    names = [fp for fp in profile.fields if found.get(fp.name, 0) > 0]
    if not names:
        return 0.0
    share = len(names) / total
    missing_required = [fp for fp in profile.fields if fp.spec.required and fp.name not in found]
    # Every card links somewhere, so a plain link says nothing about whether this is, say, a job with an application page.
    specific = [
        fp for fp in names if not fp.generic and not (fp.kind is FieldType.URL and found[fp.name] < 0.6)
    ]
    wanted_specific = len(profile.specific)
    title = profile.by_concept.get("title")
    if wanted_specific and not specific:
        return 0.0
    if title and title.name not in found and (share < 0.6 or len(specific) < 2):
        return 0.0
    if missing_required:
        if share < 0.5 or len(names) < 2:
            return 0.0
    elif share < (0.25 if any(fp.spec.required for fp in profile.fields) else 0.34):
        return 0.0
    if total >= 3 and len(names) < 2:
        return 0.0
    if strict:
        needed = 1 if total <= 3 else 2
        if len(specific) < min(needed, wanted_specific) or (total > 3 and share < 0.4):
            return 0.0
    weight = earned = 0.0
    for fp in profile.fields:
        score = found.get(fp.name, 0.0)
        importance = (1.5 if fp.spec.required else 1.0) if score else (1.0 if fp.spec.required else 0.25)
        weight += importance
        earned += importance * min(1.0, score)
    return round(earned / weight, 3)


# --------------------------------------------------------------------------- nested objects (JSON-LD, APIs, state blobs)

_SKIP_KEYS = frozenset(
    {"@context", "$schema", "__typename", "@type", "_type", "itemlistorder", "potentialaction"}
)
_WRAPPER_KEYS = frozenset(
    [
        "attribute",
        "field",
        "source",
        "node",
        "item",
        "data",
        "property",
        "prop",
        "record",
        "entity",
        "result",
        "info",
        "general",
        "basic",
        "main",
        "default",
        "value",
        "document",
        "doc",
    ]
)
_NAME_KEYS = (
    "name",
    "title",
    "displayName",
    "display_name",
    "label",
    "legalName",
    "fullName",
    "full_name",
    "rendered",
    "text",
    "value",
    "@value",
    "headline",
    "caption",
    "username",
    "login",
)
_RANGE_END = frozenset(["min", "max", "minimum", "maximum", "low", "high", "from", "to", "lower", "upper"])
_PLACE_PARTS = (
    ("streetAddress", "street", "address1", "line1"),
    ("addressLocality", "city", "locality", "town"),
    ("addressRegion", "region", "state", "stateCode", "province"),
    ("addressCountry", "country", "countryName", "countryCode"),
)


def _first(data: Mapping[str, Any], names: Iterable[str]) -> Any:
    for name in names:
        if data.get(name) not in (None, "", [], {}):
            return data[name]
    return None


def name_of(value: Any) -> str:
    """Readable name of a nested object: an organization's name, a person's name."""
    for _ in range(4):
        if isinstance(value, list):
            return ", ".join(dict.fromkeys(n for item in value[:10] if (n := name_of(item))))
        if not isinstance(value, dict):
            return html_to_text(str(value), 2000) if value is not None and not isinstance(value, bool) else ""
        value = _first(value, _NAME_KEYS)
    return ""


def place_text(value: Any, *, street: bool = False) -> str:
    """ "Berlin, BE, Germany" from a schema.org Place, PostalAddress or a similar object."""
    if isinstance(value, list):
        return "; ".join(dict.fromkeys(p for item in value[:10] if (p := place_text(item, street=street))))
    if not isinstance(value, dict):
        return name_of(value)
    address = value.get("address")
    if isinstance(address, (dict, list)) and address:
        return place_text(address, street=street)
    parts = []
    for names in _PLACE_PARTS if street else _PLACE_PARTS[1:]:
        part = clean(name_of(_first(value, names)), 120)
        if part and part not in parts:
            parts.append(part)
    if isinstance(address, str) and not parts:
        return clean(address, 300)
    return ", ".join(parts) or clean(name_of(value), 200)


def money_text(value: Any, currency: Any = None) -> Any:
    """ "120000 – 150000 USD per year" from MonetaryAmount, Offer, PriceSpecification or a {min, max, currency} object."""
    if isinstance(value, list):
        return next((m for item in value[:20] if (m := money_text(item, currency)) not in (None, "")), None)
    if not isinstance(value, dict):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return f"{_plain(value)} {currency}" if currency else value
        text = html_to_text(str(value), 200)
        return f"{text} {currency}" if currency and re.fullmatch(r"[\d.,\s]+", text) else text
    lowered = {re.sub(r"[^a-z]", "", str(key).lower()): item for key, item in value.items()}
    currency = (
        _first(lowered, ("currency", "pricecurrency", "currencycode", "salarycurrency", "unit")) or currency
    )
    currency = currency if isinstance(currency, str) and len(currency) <= 4 else None
    low = _first(
        lowered,
        (
            "minvalue",
            "lowprice",
            "minprice",
            "min",
            "minimum",
            "from",
            "minamount",
            "salarymin",
            "low",
            "minsalary",
            "rangestart",
        ),
    )
    high = _first(
        lowered,
        (
            "maxvalue",
            "highprice",
            "maxprice",
            "max",
            "maximum",
            "to",
            "maxamount",
            "salarymax",
            "high",
            "maxsalary",
            "rangeend",
        ),
    )
    period = _first(
        lowered, ("unittext", "period", "interval", "per", "unitcode", "salaryperiod", "payperiod")
    )
    if low is None and high is None:
        single = _first(
            lowered,
            (
                "price",
                "value",
                "amount",
                "saleprice",
                "currentprice",
                "pricespecification",
                "offers",
                "current",
                "formatted",
                "display",
                "text",
            ),
        )
        inner = money_text(single, currency) if single is not None else None
        if inner in (None, "") or not isinstance(inner, (str, int, float)):
            return None
        text = str(inner)
    else:
        ends = [
            _grouped(_plain(end))
            for end in (low, high)
            if end is not None and not isinstance(end, (dict, list))
        ]
        text = " – ".join(dict.fromkeys(ends)) + (f" {currency}" if currency else "")
    if isinstance(period, str) and re.fullmatch(r"[A-Za-z]{2,10}", period):
        word = {"hur": "hour", "ann": "year", "mon": "month", "wee": "week", "day": "day"}.get(
            period.lower()[:3], period.lower().removesuffix("ly")
        )
        text += f" per {word}" if " per " not in text else ""
    return clean(text, 200)


def _grouped(number: str) -> str:
    """80,000 reads better than 80000. Years and small amounts stay as they are."""
    return f"{int(number):,}" if number.isdigit() and len(number) > 4 else number


def _plain(number: Any) -> str:
    if isinstance(number, float) and number.is_integer():
        return str(int(number))
    return clean(number, 40)


def _experience_text(value: Any) -> Any:
    if isinstance(value, dict):
        months = value.get("monthsOfExperience")
        if isinstance(months, (int, float, str)) and str(months).strip().isdigit():
            years = int(months) / 12
            return f"{years:g}+ years" if years >= 1 else f"{int(months)} months"
        return _first(value, ("description", *_NAME_KEYS))
    return value


def _enum_text(value: Any) -> str:
    """ "https://schema.org/InStock" and "FULL_TIME" as words."""
    text = name_of(value).rsplit("schema.org/", 1)[-1]
    if re.fullmatch(r"[A-Z]+(?:_[A-Z]+)*", text) and len(text) > 3:
        return text.replace("_", " ").capitalize()
    if re.fullmatch(r"(?:[A-Z][a-z]+){2,4}", text):
        return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text).capitalize()
    return text


def describe(fp: FieldProfile, value: Any, owner: Mapping[str, Any], base: str) -> Any:
    """Turn a JSON value, nested or not, into something `fit` can judge."""
    concept = fp.concept
    if fp.kind is FieldType.CURRENCY:
        currency = _first(
            owner,
            (
                "priceCurrency",
                "currency",
                "salaryCurrency",
                "currencyCode",
                "price_currency",
                "salary_currency",
                "currency_code",
            ),
        )
        return money_text(value, currency if isinstance(currency, str) and len(currency) <= 4 else None)
    if concept in ("location", "address") and isinstance(value, (dict, list)):
        return place_text(value, street=concept == "address")
    if concept == "experience":
        value = _experience_text(value)
    if concept in ("employment_type", "availability"):
        items = value if isinstance(value, list) else [value]
        return ", ".join(dict.fromkeys(text for item in items[:6] if (text := _enum_text(item)))) or None
    if concept == "remote" and isinstance(value, str):
        return True if re.search(r"telecommute|remote", value, re.I) else value
    if isinstance(value, list) and fp.kind is FieldType.LIST:
        return [text for item in value[:100] if (text := name_of(item))]
    if isinstance(value, list) and fp.kind in (
        FieldType.URL,
        FieldType.IMAGE,
        FieldType.DATE,
        FieldType.NUMBER,
    ):
        return next(
            (d for item in value[:20] if (d := describe(fp, item, owner, base)) not in (None, "")), None
        )
    if isinstance(value, dict):
        if fp.kind in (FieldType.URL, FieldType.IMAGE):
            return _first(
                value, ("url", "contentUrl", "src", "href", "@id", "link", "original", "large", "medium")
            )
        if concept == "rating":
            return _first(value, ("ratingValue", "value", "average", "score", "rating", "avg"))
        if concept in ("review_count", "reviews"):
            return _first(value, ("reviewCount", "ratingCount", "count", "total", "totalCount"))
        if fp.kind is FieldType.DATE:
            return _first(value, ("date", "datetime", "iso", "value", "timestamp"))
        return name_of(value) or None
    if isinstance(value, list):
        return name_of(value) or None
    return value


def flatten(
    data: Mapping[str, Any], family: str | None, *, depth: int = 4, limit: int = 400
) -> list[tuple[tuple[str, ...], Any, Mapping[str, Any], int]]:
    """Every (path words, value, containing object, depth) of a nested object, wrappers such as "attributes" left out."""
    out: list[tuple[tuple[str, ...], Any, Mapping[str, Any], int]] = []
    queue: list[tuple[Mapping[str, Any], tuple[str, ...], int]] = [(data, (), 0)]
    for node, prefix, level in queue:
        for key, value in node.items():
            if len(out) >= limit:
                return out
            if not isinstance(key, str) or key.lower() in _SKIP_KEYS or value in (None, "", [], {}):
                continue
            words = tokens(key.lstrip("@_$"))
            if not words:
                continue
            wrapper = isinstance(value, dict) and len(words) == 1 and words[0] in _WRAPPER_KEYS
            path = prefix if wrapper else (prefix + words)[-8:]
            if not wrapper:
                out.append((path, value, node, level))
            if isinstance(value, dict) and level < depth:
                queue.append((value, path, level + (0 if wrapper else 1)))
            elif (
                isinstance(value, list)
                and value
                and level < depth
                and isinstance(value[0], dict)
                and len(value) <= 3
                and len(value[0]) > 1
            ):
                queue.append((value[0], path, level + 1))
    return out


def map_object(data: Mapping[str, Any], profile: SchemaProfile, base: str) -> dict[str, Found]:
    """Fill the schema from one nested object. Keys are compared with their parents: author.name is never the title."""
    entries = flatten(data, profile.family)
    found: dict[str, Found] = {}
    for fp in profile.fields:
        ranked = []
        for order, (path, value, owner, level) in enumerate(entries):
            if (
                fp.kind is FieldType.CURRENCY
                and _RANGE_END.intersection(path[-2:])
                and not _RANGE_END.intersection(fp.words)
            ):
                continue  # salary_min and salary_max are joined below
            score = match(fp, identify(path, profile.family)) * 0.93**level
            if level and fp.generic and len(path) > 1:
                score *= 0.7
            if score >= 0.4:
                ranked.append((-score, order, value, owner))
        for negative, _, value, owner in sorted(ranked, key=lambda item: item[:2])[:12]:
            fitted = fit(fp, describe(fp, value, owner, base), base, labelled=True)
            if fitted not in (None, "", []):
                found[fp.name] = Found(fitted, round(-negative, 3))
                break
    _fill_from_parts(found, profile, data)
    return found


def _fill_from_parts(found: dict[str, Found], profile: SchemaProfile, data: Mapping[str, Any]) -> None:
    """Values that sites spread over several keys: salary_min and salary_max, remote flags, city and country."""
    lowered = {
        re.sub(r"[^a-z]", "", str(key).lower()): value
        for key, value in data.items()
        if not isinstance(value, (dict, list))
    }
    for concept in ("salary", "price"):
        fp = profile.by_concept.get(concept)
        if not fp or fp.name in found:
            continue
        low = _first(lowered, (f"{concept}min", f"min{concept}", f"{concept}from", f"{concept}low"))
        high = _first(lowered, (f"{concept}max", f"max{concept}", f"{concept}to", f"{concept}high"))
        if low is not None or high is not None:
            text = money_text(
                {
                    "min": low,
                    "max": high,
                    "currency": _first(lowered, (f"{concept}currency", "currency", "currencycode")),
                    "period": _first(lowered, (f"{concept}period", f"{concept}interval", "payperiod")),
                }
            )
            if text:
                found[fp.name] = Found(text, 0.85)
    location = profile.by_concept.get("location")
    if location:
        remote = str(data.get("jobLocationType") or "").upper() == "TELECOMMUTE" or data.get("remote") is True
        if location.name not in found:
            text = place_text(
                {
                    key: value
                    for key, value in data.items()
                    if key.lower() in ("city", "region", "state", "country", "locality")
                }
            )
            if remote:
                allowed = place_text(data.get("applicantLocationRequirements") or "")
                text = f"Remote ({allowed or text})" if allowed or text else "Remote"
            if text:
                found[location.name] = Found(text, 0.8)


def tidy(value: Any) -> Any:
    """Last step for every value an extractor returns."""
    if isinstance(value, str) and value.isprintable() and len(value) < 2000:
        return value
    return scrub(value, depth=6, budget=[2000])
