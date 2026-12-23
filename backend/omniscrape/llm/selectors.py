"""Runs field selectors on a page and judges whether they really work there."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any
from urllib.parse import urljoin, urlsplit

from lxml import etree
from lxml.cssselect import CSSSelector
from lxml.html import HtmlElement

from omniscrape.contracts import FieldSpec, PageDocument, SchemaSpec
from omniscrape.enums import FieldType
from omniscrape.llm.page import base_url, body_of, squash, text_of

MAX_ITEMS = 500
_MAX_LIST = 50
_SCRAPY_SUFFIX = re.compile(r"::(text|attr\(\s*['\"]?([\w:-]+)['\"]?\s*\))\s*$")
_TEXT_ATTRIBUTES = {
    "text",
    "textcontent",
    "innertext",
    "inner_text",
    "innerhtml",
    "content()",
    "text()",
    "none",
    "null",
    "",
}
_DATE_WORDS = re.compile(r"\d|today|yesterday|ago|just now|tomorrow|asap|immediate|ongoing|now", re.I)
_MONEY = re.compile(
    r"^\W*(?:from|up to|ca\.?|approx\.?|about|starting at)?\s*\d|\d.*(?:[$€£¥₹]|\b(?:usd|eur|gbp|chf|sek|inr|cad|aud|k|per|an?)\b)|[$€£¥₹]\s?\d"
    r"|\b(?:usd|eur|gbp|chf)\s?\d|\d\s?k\b|\d{1,3}[.,]\d{3}|\b(?:free|negotiable|competitive|on request|tba|tbd|call|varies|doe|sold)\b",
    re.I | re.S,
)
_ADDRESS = re.compile(r"^(?:https?://|www\.|/)\S+$", re.I)

Select = Callable[[HtmlElement], list[Any]]


@dataclass(slots=True)
class FieldRule:
    spec: FieldSpec
    selector: str
    attribute: str | None = None


@dataclass(slots=True)
class PageRules:
    """Where the records and their fields are on every page built from one template."""

    item: str | None  # None: the page is about a single record
    fields: list[FieldRule] = field(default_factory=list)

    def run(self, doc: PageDocument) -> list[dict[str, Any]]:
        """One dict of raw values per record. Records without their main field are left out."""
        base = base_url(doc)
        rows = [
            {rule.spec.name: value for rule in self.fields if (value := read_field(item, rule, base))}
            for item in self.items(doc)
        ]
        main = main_field([rule.spec for rule in self.fields])
        return [row for row in rows if row and (main is None or main.name in row)]

    def items(self, doc: PageDocument) -> list[HtmlElement]:
        if self.item is None:
            return [body_of(doc)]
        nodes = [n for n in select(doc.tree, self.item) if isinstance(n, HtmlElement)][: MAX_ITEMS * 2]
        # A loose selector can match a wrapper as well as the records in it. The innermost matches are the records.
        chosen = set(nodes)
        wrappers = {ancestor for node in nodes for ancestor in node.iterancestors() if ancestor in chosen}
        return [n for n in nodes if n not in wrappers][:MAX_ITEMS]


def main_field(fields: list[FieldSpec]) -> FieldSpec | None:
    """The field that names a record: the first one that is required and part of its identity."""
    for wanted in (lambda f: f.required and f.identity, lambda f: f.required, lambda f: f.identity):
        if found := next((f for f in fields if wanted(f)), None):
            return found
    return None


@lru_cache(maxsize=2048)
def _compile(selector: str) -> Select:
    selector = selector.strip()
    if len(selector) > 500:
        raise ValueError("Selector is too long")
    if selector.startswith(("/", "./", "(")):
        # "//a" would search the whole document even from inside one record.
        relative = f".{selector}" if selector.startswith("//") else selector
        try:
            xpath = etree.XPath(relative)
        except etree.XPathError as exc:
            raise ValueError(f"Invalid XPath: {selector}") from exc
        return lambda node: _as_list(xpath(node))
    if selector.startswith(">"):
        selector = f":scope {selector}"
    try:
        return CSSSelector(selector, translator="html")
    except Exception as exc:  # cssselect raises several unrelated types for bad input
        raise ValueError(f"Invalid CSS selector: {selector}") from exc


def _as_list(result: Any) -> list[Any]:
    if isinstance(result, list):
        return result
    return [] if result is None or isinstance(result, bool) else [str(result)]


def select(node: HtmlElement, selector: str) -> list[Any]:
    """Matches in document order. A selector that is invalid or fails on this page matches nothing."""
    try:
        return _compile(selector)(node)
    except (ValueError, etree.XPathError):
        return []


def is_valid(selector: str) -> bool:
    try:
        _compile(selector)
    except ValueError:
        return False
    return True


def make_rule(spec: FieldSpec, selector: str | None, attribute: str | None) -> FieldRule | None:
    """A rule from a model's answer, or None when it can't be used. Understands ::text and ::attr(x) endings."""
    selector = (selector or "").strip()
    if suffix := _SCRAPY_SUFFIX.search(selector):
        selector, attribute = selector[: suffix.start()].strip(), suffix.group(2) or attribute
    attribute = (attribute or "").strip().lstrip("@").lower()
    if not selector or not is_valid(selector):
        return None
    return FieldRule(spec, selector, None if attribute in _TEXT_ATTRIBUTES else attribute)


def read_field(item: HtmlElement, rule: FieldRule, base: str) -> str | list[str] | None:
    values: list[str] = []
    for match in select(item, rule.selector):
        value = squash(str(match)) if not isinstance(match, HtmlElement) else _read_node(match, rule)
        if value and rule.spec.type in (FieldType.URL, FieldType.IMAGE):
            value = _address(base, value)
        elif value and rule.spec.type is FieldType.EMAIL:
            value = value.removeprefix("mailto:").split("?")[0]
        if value and value not in values:
            values.append(value)
            if rule.spec.type is not FieldType.LIST or len(values) >= _MAX_LIST:
                break
    if rule.spec.type is FieldType.LIST:
        return values or None
    return values[0] if values else None


def _read_node(node: HtmlElement, rule: FieldRule) -> str:
    if rule.attribute:
        return squash(node.get(rule.attribute) or "")
    if rule.spec.type is FieldType.URL:
        link = node if node.get("href") else next(iter(node.xpath(".//a[@href] | ancestor::a[@href]")), None)
        if link is not None:
            return squash(link.get("href"))
        text = text_of(node)
        return text if _ADDRESS.match(text) else ""
    if rule.spec.type is FieldType.IMAGE:
        image = node if node.tag in ("img", "source") else next(iter(node.xpath(".//img")), node)
        return squash(
            next(
                (
                    v
                    for name in ("data-src", "src", "content", "href")
                    if (v := image.get(name)) and not v.startswith("data:")
                ),
                "",
            )
        )
    if node.tag == "meta":
        return squash(node.get("content") or "")
    text = text_of(node)
    if rule.spec.type in (FieldType.EMAIL, FieldType.PHONE) and not _fits_type(text, rule.spec.type):
        scheme = "mailto:" if rule.spec.type is FieldType.EMAIL else "tel:"
        hidden = node.xpath("descendant-or-self::a[starts-with(@href, $scheme)]/@href", scheme=scheme)
        return squash(str(hidden[0]).removeprefix(scheme)) if hidden else text
    if rule.spec.type is FieldType.DATE and node.get("datetime"):
        return squash(node.get("datetime"))
    return text or squash(node.get("content") or node.get("value") or "")


def _address(base: str, value: str) -> str:
    try:
        absolute = urljoin(base, value)
        return absolute if urlsplit(absolute).scheme in ("http", "https") else ""
    except ValueError:
        return ""


# --------------------------------------------------------------------------- judging


def verify(rules: PageRules, doc: PageDocument, schema: SchemaSpec) -> tuple[PageRules | None, int]:
    """The rules that give sensible, varied values on this page, and how many were thrown out. None when too few are left.

    This is the safeguard against wrong or manipulated model output: a selector earns its place by what it matches.
    """
    items = rules.items(doc)
    if not items or (rules.item is not None and items[0].tag in ("body", "html")):
        return None, len(rules.fields)
    base = base_url(doc)
    main = main_field(schema.fields) or schema.fields[0]
    kept: list[FieldRule] = []
    seen_rules: set[tuple[str, str | None]] = set()
    item_texts = [text_of(item) for item in items] if rules.item is not None else []
    ordered = sorted(rules.fields, key=lambda r: (r.spec.name != main.name, not r.spec.identity))
    for rule in ordered:
        values = [read_field(item, rule, base) for item in items]
        key = (rule.selector, rule.attribute or ("href" if rule.spec.type is FieldType.URL else None))
        if key in seen_rules or not _plausible(rule, values, item_texts, is_main=rule.spec.name == main.name):
            continue
        if rules.item is None and rule.spec.name == main.name and len(select(items[0], rule.selector)) >= 5:
            continue  # a page about one record doesn't have five titles
        seen_rules.add(key)
        kept.append(rule)
    rejected = len(rules.fields) - len(kept)
    names = {rule.spec.name for rule in kept}
    wanted_main = any(rule.spec.name == main.name for rule in rules.fields)
    if main.name not in names and (
        wanted_main or main.required or len(kept) < max(2, len(schema.fields) / 2)
    ):
        return None, rejected
    order = {f.name: i for i, f in enumerate(schema.fields)}
    kept.sort(key=lambda r: order[r.spec.name])
    return PageRules(rules.item, kept), rejected


def _plausible(rule: FieldRule, values: list[Any], item_texts: list[str], *, is_main: bool) -> bool:
    filled = [v if isinstance(v, str) else " ".join(v) for v in values if v]
    if not filled:
        return False
    total, kind = len(values), rule.spec.type
    if is_main and len(filled) < total * 0.5:
        return False
    distinct = len(set(filled)) / len(filled)
    if is_main:
        if len(filled) >= 3 and distinct < 0.5:
            return False
        if kind is FieldType.TEXT and sum(len(v) for v in filled) / len(filled) > 300:
            return False
    if kind is FieldType.URL and len(filled) >= 3 and distinct * len(filled) == 1:
        return False  # the same address in every record is a menu or a logo
    if item_texts and kind is not FieldType.URL and not rule.attribute:
        whole = sum(
            bool(v) and v == text and len(text) > 40 for v, text in zip(values, item_texts, strict=True)
        )
        if whole > len(filled) * 0.5:
            return False  # it matched the record, not the field
    return sum(_fits_type(v, kind) for v in filled) >= len(filled) * 0.6


def _fits_type(value: str, kind: FieldType) -> bool:
    match kind:
        case FieldType.EMAIL:
            return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value))
        case FieldType.PHONE:
            return len(re.sub(r"\D", "", value)) >= 5
        case FieldType.NUMBER:
            return any(c.isdigit() for c in value) and len(value) <= 80
        case FieldType.CURRENCY:
            return bool(_MONEY.search(value)) and len(value) <= 120
        case FieldType.DATE:
            return bool(_DATE_WORDS.search(value)) and len(value) <= 80
        case FieldType.URL | FieldType.IMAGE:
            return value.startswith("http")
    return True
