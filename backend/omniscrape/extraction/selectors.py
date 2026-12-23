"""Extraction with selectors a person or a plan supplied: CSS, or XPath when it starts with "/", "./" or "("."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from lxml import etree
from lxml.html import HtmlElement

from omniscrape.contracts import FieldSpec, PageDocument, RecordDraft
from omniscrape.enums import ErrorClass, FieldType
from omniscrape.errors import ExtractionError
from omniscrape.extraction.dom import Dom, Node, dom_of
from omniscrape.extraction.facts import image_source
from omniscrape.extraction.repeated import choose_columns, read_columns
from omniscrape.extraction.schema_match import SchemaProfile, fit, tidy
from omniscrape.extraction.text import absolute_url, clean, clean_block

_LIMIT = 3000
_XPATH = re.compile(r"^(?:\.?/|\(|\.\.)")
_ATTR_SUFFIX = re.compile(r"\s*(?:::attr\(\s*([\w:-]{1,60})\s*\)|::text)\s*$")


@lru_cache(maxsize=512)
def _compiled(selector: str, scoped: bool) -> Any:
    try:
        if _XPATH.match(selector):
            path = "." + selector if scoped and selector.startswith("/") else selector
            return etree.XPath(path)
        from cssselect import HTMLTranslator

        return etree.XPath(HTMLTranslator().css_to_xpath(selector, prefix="descendant-or-self::"))
    except Exception as exc:  # cssselect and lxml raise several unrelated types
        raise ExtractionError(f"Selector {selector!r} is not valid: {exc}", ErrorClass.NO_DATA) from exc


def split_attribute(selector: str) -> tuple[str, str | None]:
    """Accept Scrapy's "a::attr(href)" and "h1::text" endings."""
    match = _ATTR_SUFFIX.search(selector)
    return (selector[: match.start()].strip() or "*", match[1]) if match else (selector, None)


def select(root: HtmlElement, selector: str, *, scoped: bool = False) -> list[Any]:
    selector = selector.strip()
    if scoped and selector in ("", ".", ":scope", "*"):
        return [root]
    try:
        found = _compiled(selector, scoped)(root)
    except etree.XPathError:
        return []
    return found[:_LIMIT] if isinstance(found, list) else [found]


def value_of(item: Any, spec: FieldSpec, attribute: str | None) -> Any:
    """What a matched node contributes: the named attribute, a link's address for URL fields, otherwise its text."""
    if not isinstance(item, HtmlElement):
        return clean_block(item) if isinstance(item, str) else item
    if attribute:
        return item.get(attribute)
    if spec.type in (FieldType.URL, FieldType.IMAGE):
        if spec.type is FieldType.IMAGE:
            picture = item if item.tag == "img" else item.find(".//img")
            if picture is not None and (source := image_source(Node(picture, "img", None, 0, 0))):
                return source
        for candidate in [item, *item.iterfind(".//a")][:2]:
            if link := candidate.get("href") or candidate.get("src") or candidate.get("content"):
                return link
        return clean(item.text_content())
    if item.tag in ("meta", "link", "input", "data"):
        return item.get("content") or item.get("value") or item.get("href")
    if spec.type is FieldType.DATE and item.tag == "time" and item.get("datetime"):
        return item.get("datetime")
    if item.tag == "img":
        return item.get("alt")
    text = Dom(item).root.block_text() if len(item) else clean(item.text)
    return text or clean(item.text_content())


def read_field(scope: HtmlElement, spec: FieldSpec, base: str, *, scoped: bool) -> Any:
    selector, suffix = split_attribute(spec.selector or "")
    matches = select(scope, selector, scoped=scoped)
    if not matches:
        return None
    attribute = spec.attribute or suffix
    if spec.type is FieldType.LIST:
        return [
            text for item in matches[:200] if (text := clean(value_of(item, spec, attribute), 2000))
        ] or None
    for item in matches[:20]:
        value = value_of(item, spec, attribute)
        if value in (None, ""):
            continue
        if spec.type in (FieldType.URL, FieldType.IMAGE) or (
            attribute in ("href", "src") and spec.type is FieldType.TEXT
        ):
            value = absolute_url(value, base)
        if value not in (None, ""):
            return value
    return None


def extract_with_selectors(doc: PageDocument, profile: SchemaProfile, base: str) -> list[RecordDraft]:
    """Records from explicit selectors. Fields without one are matched by the usual rules inside each item."""
    schema = profile.spec
    tree = dom_of(doc) and doc.tree
    given = [spec for spec in schema.fields if spec.selector]
    if schema.item_selector:
        items = [
            item
            for item in select(tree, split_attribute(schema.item_selector)[0])
            if isinstance(item, HtmlElement)
        ]
    elif given:
        items = _items_around(tree, given)
    else:
        return []
    if not items:
        return []
    whole_page = items == [tree]
    guessed = (
        _guess_rest(items, profile, base)
        if len(given) < len(schema.fields) and not whole_page
        else [{} for _ in items]
    )
    records = []
    for item, extra in zip(items, guessed, strict=True):
        data: dict[str, Any] = {}
        for spec in given:
            value = read_field(item, spec, base, scoped=not whole_page)
            if value not in (None, "", []):
                data[spec.name] = tidy(value)
        found = len(data)
        for name, value in extra.items():
            data.setdefault(name, value)
        fields = [name for name in data if name != "_url"]
        if not fields or (given and not found) or (len(fields) < 2 and len(schema.fields) >= 3):
            continue
        share = len(fields) / len(schema.fields)
        confidence = round(0.6 + 0.38 * share if given else 0.45 + 0.45 * share, 3)
        records.append(RecordDraft(schema.entity, data, "selectors", confidence, is_detail=whole_page))
    return records


def _items_around(tree: HtmlElement, given: list[FieldSpec]) -> list[HtmlElement]:
    """Containers of single records when only the fields have selectors: climb from each match until the next one shares the parent."""
    matches: list[HtmlElement] = []
    for spec in given:
        found = [
            node
            for node in select(tree, split_attribute(spec.selector or "")[0])
            if isinstance(node, HtmlElement)
        ]
        if len(found) >= 2 and (len(found) > len(matches)) and spec.type is not FieldType.LIST:
            matches = found
            if spec.required or spec.identity:
                break
    if len(matches) < 2:
        return [tree]
    counts: dict[HtmlElement, int] = {}
    for node in matches:
        for up in [node, *node.iterancestors()]:
            counts[up] = counts.get(up, 0) + 1
    items = []
    for node in matches:
        box = node
        for up in node.iterancestors():
            if counts[up] > 1:
                break
            box = up
        items.append(box)
    return list(dict.fromkeys(items))


def _guess_rest(items: list[HtmlElement], profile: SchemaProfile, base: str) -> list[dict[str, Any]]:
    nodes = [Dom(item).root for item in items]
    for node in nodes:  # read the item as an item: its own classes describe the record, not a field
        node.region = 0
    columns = read_columns(nodes, profile, range(len(nodes)))
    chosen = choose_columns(profile, columns, len(nodes), base)
    out: list[dict[str, Any]] = []
    fields = {fp.name: fp for fp in profile.fields if not fp.spec.selector}
    for index in range(len(nodes)):
        data: dict[str, Any] = {}
        for name, choice in chosen.items():
            fact = columns[choice.column].facts.get(index)
            if not fact or (name != "_url" and name not in fields):
                continue
            value = (
                absolute_url(fact.text, base)
                if name == "_url"
                else fit(fields[name], fact.text, base, labelled=choice.score >= 0.5)
            )
            if value not in (None, "", []):
                data[name] = tidy(value)
        if (url := profile.by_concept.get("url")) and data.get(url.name) == data.get("_url"):
            data.pop("_url", None)
        out.append(data)
    return out
