"""Data that pages publish for machines: JSON-LD, microdata, RDFa, OpenGraph and JSON embedded in scripts.

With a schema, matching items become records of the schema's entity. Without one, every item becomes a `structured`
record: its own properties plus `_format` (json_ld, microdata, rdfa, opengraph, embedded_json) and `_type`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import orjson

from omniscrape.contracts import PageDocument, RecordDraft, SchemaSpec
from omniscrape.extraction.dom import prepare
from omniscrape.extraction.json_records import RecordArray, best_mapped, find_arrays
from omniscrape.extraction.schema_match import (
    Found,
    SchemaProfile,
    compile_schema,
    html_to_text,
    judge,
    map_object,
    strong_fields,
    tidy,
)
from omniscrape.extraction.text import absolute_url, clean, scrub, tokens
from omniscrape.extraction.vocab import FAMILY_OF_TYPE, families_match

MAX_SCRIPT = 6_000_000
MAX_ITEMS = 2000
# Types that describe the page or the site around the content.
_INFRASTRUCTURE = frozenset(
    [
        "website",
        "webpage",
        "collectionpage",
        "aboutpage",
        "contactpage",
        "itempage",
        "searchresultspage",
        "profilepage",
        "faqpage",
        "checkoutpage",
        "breadcrumblist",
        "sitenavigationelement",
        "wpheader",
        "wpfooter",
        "wpsidebar",
        "wpadblock",
        "searchaction",
        "readaction",
        "imageobject",
        "organization",
        "person",
        "listitem",
        "itemlist",
        "entrypoint",
        "speakablespecification",
        "offer",
        "aggregaterating",
        "rating",
        "postaladdress",
        "place",
        "geocoordinates",
        "contactpoint",
        "brand",
        "monetaryamount",
        "quantitativevalue",
        "propertyvalue",
    ]
)
_STATE = re.compile(
    r"(?:window|self|globalThis|var|let|const)[.\s\[\"']{1,3}(?P<name>[A-Za-z_$][\w$]{1,60})[\"'\]]{0,2}(?:\s*\|\|\s*\{\})?\s*=\s*(?P<parse>JSON\.parse\(\s*)?(?=[\[{\"'])"
)
_NEXT_FLIGHT = re.compile(r"self\.__next_f\.push\(\s*(?=\[)")
_UNDEFINED = re.compile(r"(?<=[:\[,])\s*undefined\s*(?=[,}\]])")
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")
_CONTROL_IN_STRING = re.compile(r"[\x00-\x1f]")
_DECODER = json.JSONDecoder(strict=False)


@dataclass(slots=True)
class Item:
    format: str
    type: str
    data: dict[str, Any]
    path: str = ""


# --------------------------------------------------------------------------- reading


def loads(text: str) -> Any:
    """Parse JSON that people write by hand: comments around it, raw line breaks, trailing commas."""
    text = (
        text.strip()
        .removeprefix("<!--")
        .removesuffix("-->")
        .strip()
        .removeprefix("<![CDATA[")
        .removesuffix("]]>")
        .strip()
        .rstrip(";")
    )
    if not text or len(text) > MAX_SCRIPT:
        return None
    for attempt in range(3):
        try:
            return orjson.loads(text.encode("utf-8", "replace"))
        except (orjson.JSONDecodeError, RecursionError):
            text = (
                _TRAILING_COMMA.sub(r"\1", _CONTROL_IN_STRING.sub(" ", text))
                if attempt == 0
                else _UNDEFINED.sub("null", text)
            )
    return None


def read_json_ld(doc: PageDocument) -> list[Item]:
    items: list[Item] = []
    for node in prepare(doc).fast.css('script[type*="ld+json"]')[:100]:
        payload = loads(node.text(deep=True) or "")
        for entry in _graph(payload):
            if len(items) >= MAX_ITEMS:
                return items
            items.append(Item("json_ld", _type_of(entry), entry))
    return items


def _graph(payload: Any) -> Iterator[dict[str, Any]]:
    """Flatten lists, @graph and ItemList into the items they carry. References by @id are resolved one level deep."""
    queue = [payload]
    out: list[dict[str, Any]] = []
    for value in queue:
        if len(out) > MAX_ITEMS:
            break
        if isinstance(value, list):
            queue.extend(value[:MAX_ITEMS])
        elif isinstance(value, dict):
            graph = value.get("@graph")
            if isinstance(graph, (list, dict)):
                queue.append(graph)
            if not isinstance(graph, (list, dict)) or "@type" in value:
                out.append(value)
            for key in ("itemListElement", "mainEntity", "hasPart"):
                for entry in value.get(key) if isinstance(value.get(key), list) else [value.get(key)]:
                    inner = (
                        entry.get("item")
                        if isinstance(entry, dict) and isinstance(entry.get("item"), dict)
                        else entry
                    )
                    if (
                        isinstance(inner, dict)
                        and ("name" in inner or "title" in inner or "headline" in inner)
                        and _type_of(inner).lower() not in ("listitem", "")
                    ):
                        queue.append(inner)
    by_id = {item["@id"]: item for item in out if isinstance(item.get("@id"), str) and len(item) > 1}
    for item in out:
        yield {key: _resolve(value, by_id, item) for key, value in item.items()}


def _resolve(value: Any, by_id: Mapping[str, dict[str, Any]], owner: dict[str, Any]) -> Any:
    if isinstance(value, dict) and set(value) == {"@id"} and isinstance(value["@id"], str):
        target = by_id.get(value["@id"])
        if target is not None and target is not owner:
            return {key: inner for key, inner in target.items() if not isinstance(inner, (dict, list))}
    if isinstance(value, list) and len(value) <= 50:
        return [_resolve(item, by_id, owner) if isinstance(item, dict) else item for item in value]
    return value


def _type_of(item: Mapping[str, Any]) -> str:
    kind = item.get("@type") or item.get("_type") or ""
    if isinstance(kind, list):
        kind = next((k for k in kind if isinstance(k, str)), "")
    return clean(str(kind), 120).rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1].rsplit(":", 1)[-1]


_VALUE_ATTRS = {
    "meta": "content",
    "link": "href",
    "a": "href",
    "area": "href",
    "img": "src",
    "source": "src",
    "audio": "src",
    "video": "src",
    "iframe": "src",
    "embed": "src",
    "object": "data",
    "time": "datetime",
    "data": "value",
    "meter": "value",
}


def read_microdata(doc: PageDocument) -> list[Item]:
    """schema.org microdata (itemscope and itemprop), nested items included."""
    if "itemscope" not in doc.html and "ITEMSCOPE" not in doc.html:
        return []
    tree = prepare(doc).tree
    scopes = tree.xpath("//*[@itemscope]")[:MAX_ITEMS]
    data: dict[Any, dict[str, Any]] = {scope: {} for scope in scopes}
    nested: set[Any] = set()
    for prop in tree.xpath("//*[@itemprop]")[:50_000]:
        owner = next((up for up in prop.iterancestors() if up in data), None)
        if owner is None:
            continue
        if prop in data:
            nested.add(prop)
            value: Any = data[prop]
        else:
            value = _attribute_value(prop, doc.url)
        for name in prop.get("itemprop", "").split()[:5]:
            _put(data[owner], name.rsplit("/", 1)[-1], value)
    items = []
    for scope in scopes:
        kind = clean(scope.get("itemtype"), 200).split(" ")[0].rstrip("/").rsplit("/", 1)[-1]
        if kind:
            data[scope]["@type"] = kind
        if scope not in nested and len(data[scope]) > 1:
            items.append(Item("microdata", kind, data[scope]))
    return items


def _attribute_value(el: Any, base: str) -> str:
    if content := el.get("content"):
        return clean(content)
    name = _VALUE_ATTRS.get(el.tag)
    value = el.get(name) if name else None
    if value:
        return (
            (absolute_url(value, base) or clean(value))
            if name in ("href", "src", "data") and el.tag != "object"
            else clean(value)
        )
    return clean(el.text_content())


def _put(target: dict[str, Any], name: str, value: Any) -> None:
    if value in (None, ""):
        return
    if name in target:
        current = target[name]
        if isinstance(current, list):
            if len(current) < 200:
                current.append(value)
        else:
            target[name] = [current, value]
    else:
        target[name] = value


def read_rdfa(doc: PageDocument) -> list[Item]:
    """RDFa Lite: typeof and property."""
    if "typeof=" not in doc.html:
        return []
    tree = prepare(doc).tree
    scopes = tree.xpath("//*[@typeof]")[:MAX_ITEMS]
    data: dict[Any, dict[str, Any]] = {scope: {} for scope in scopes}
    nested: set[Any] = set()
    for prop in tree.xpath("//body//*[@property]")[:50_000]:
        owner = next((up for up in prop.iterancestors() if up in data), None)
        if owner is None:
            continue
        if prop in data:
            nested.add(prop)
        value: Any = data[prop] if prop in data else _attribute_value(prop, doc.url)
        for name in prop.get("property", "").split()[:5]:
            _put(data[owner], name.rsplit("/", 1)[-1].rsplit(":", 1)[-1], value)
    items = []
    for scope in scopes:
        kind = clean(scope.get("typeof"), 200).split(" ")[0].rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        data[scope]["@type"] = kind
        if scope not in nested and len(data[scope]) > 1:
            items.append(Item("rdfa", kind, data[scope]))
    return items


def read_opengraph(doc: PageDocument) -> Item | None:
    data: dict[str, Any] = {}
    for node in prepare(doc).fast.css("meta[property], meta[name]")[:500]:
        name = (node.attributes.get("property") or node.attributes.get("name") or "").strip().lower()
        prefix, _, rest = name.partition(":")
        if rest and prefix in ("og", "article", "product", "book", "profile", "video", "music", "twitter"):
            key = rest.replace(":", "_") if prefix == "og" else name.replace(":", "_")
            if prefix == "twitter" and rest in data:
                continue
            _put(data, key, clean(node.attributes.get("content"), 3000))
    return (
        Item("opengraph", clean(data.get("type") if isinstance(data.get("type"), str) else "", 60), data)
        if len(data) >= 2
        else None
    )


def read_embedded_json(doc: PageDocument) -> list[tuple[str, Any]]:
    """(name, value) of the JSON in application/json scripts, window.__STATE__ assignments and Next.js flight data."""
    found: list[tuple[str, Any]] = []
    flight: list[str] = []
    for node in prepare(doc).fast.css("script")[:400]:
        kind = (node.attributes.get("type") or "").lower()
        if "ld+json" in kind or node.attributes.get("src"):
            continue
        text = node.text(deep=True) or ""
        if len(text) < 20 or len(text) > MAX_SCRIPT:
            continue
        if "json" in kind:
            if (value := loads(text)) is not None:
                found.append(
                    (node.attributes.get("id") or node.attributes.get("data-hypernova-key") or "json", value)
                )
            continue
        if kind and "javascript" not in kind and kind not in ("module", "text/babel"):
            continue
        for match in _NEXT_FLIGHT.finditer(text):
            chunk = _decode(text, match.end())
            if isinstance(chunk, list) and len(chunk) == 2 and isinstance(chunk[1], str):
                flight.append(chunk[1])
        position = 0
        for _ in range(40):
            match = _STATE.search(text, position)
            if not match:
                break
            position = match.end()
            value, end = _decode_at(text, position)
            if value is None and end == position:
                continue
            position = max(position, end)
            if isinstance(value, str) and (match["parse"] or value[:1] in "[{"):
                value = loads(value)
            if isinstance(value, (dict, list)) and value:
                found.append((match["name"], value))
        if len(found) >= 60:
            break
    if flight:
        found += [("next_flight", value) for value in _flight_values("".join(flight))]
    return found


def _decode_at(text: str, position: int) -> tuple[Any, int]:
    """Decode the JSON value that starts here. JavaScript literals with `undefined` get a second chance."""
    if text[position] == "'":  # JSON.parse('...')
        end = position + 1
        while (end := text.find("'", end)) > 0 and text[end - 1] == "\\":
            end += 1
        if end <= 0:
            return None, position
        body = text[position + 1 : end].replace("\\'", "'").replace("\\\\", "\\")
        return body, end + 1
    try:
        return _DECODER.raw_decode(text, position)
    except (ValueError, RecursionError):
        pass
    head = text[position : position + 2_000_000]
    if "undefined" in head or re.search(r",\s*[}\]]", head[:200_000]):
        patched = _TRAILING_COMMA.sub(r"\1", _UNDEFINED.sub("null", head))
        try:
            value, _ = _DECODER.raw_decode(patched)
        except (ValueError, RecursionError):
            return None, position
        return value, position + 1
    return None, position


def _decode(text: str, position: int) -> Any:
    try:
        return _DECODER.raw_decode(text, position)[0]
    except (ValueError, RecursionError):
        return None


def _flight_values(stream: str) -> list[Any]:
    """Objects inside the React flight stream: lines such as 5:["$","div",null,{"jobs":[...]}]."""
    values = []
    for line in stream[:MAX_SCRIPT].split("\n")[:2000]:
        _, colon, body = line.partition(":")
        if colon and body[:1] in "[{":
            value = _decode(body, 0)
            if value is not None:
                values.append(value)
    return values


# --------------------------------------------------------------------------- records


def read_items(doc: PageDocument) -> list[Item]:
    items = read_json_ld(doc) + read_microdata(doc) + read_rdfa(doc)
    return [item for item in items if item.data]


def extract_structured_records(doc: PageDocument, schema: SchemaSpec | None, base: str) -> list[RecordDraft]:
    return _schema_records(doc, compile_schema(schema), base) if schema else _generic_records(doc)


def _schema_records(doc: PageDocument, profile: SchemaProfile, base: str) -> list[RecordDraft]:
    drafts: list[RecordDraft] = []
    for item in read_items(doc):
        kind = item.type.lower()
        family = FAMILY_OF_TYPE.get(kind)
        if kind in _INFRASTRUCTURE and (profile.family is None or family != profile.family):
            continue
        if family and profile.family and not families_match(family, profile.family):
            continue
        found = map_object(item.data, profile, base)
        scores = {name: value.score for name, value in found.items()}
        confidence = judge(profile, scores)
        if not confidence:
            continue
        # A type that isn't known to be the wanted kind, such as VideoObject, has to look like it in more than a title and a date.
        if (
            kind
            and not family
            and profile.family
            and strong_fields(profile, scores) < min(2, len(profile.specific))
        ):
            continue
        if family and family == profile.family:
            confidence = round(min(0.98, confidence + 0.05), 3)
        drafts.append(_draft(profile, found, item.data, item.format, confidence, base))
    if drafts:
        drafts = _join_same(drafts)
        if len(drafts) == 1:
            drafts[0].is_detail = _about_page(drafts[0], doc)
        return drafts
    best: list[RecordDraft] = []
    for name, value in read_embedded_json(doc):
        found_records = _from_state(name, value, profile, base)
        if sum(d.confidence for d in found_records) > sum(d.confidence for d in best):
            best = found_records
    if len(best) == 1:
        best[0].is_detail = _about_page(best[0], doc)
    return best


def _draft(
    profile: SchemaProfile,
    found: Mapping[str, Found],
    source: Mapping[str, Any],
    method: str,
    confidence: float,
    base: str,
) -> RecordDraft:
    data = {fp.name: tidy(found[fp.name].value) for fp in profile.fields if fp.name in found}
    link = next(
        (
            url
            for key in ("url", "@id", "link", "href", "permalink", "canonicalUrl", "absolute_url")
            if isinstance(source.get(key), str)
            and "#" not in source[key]
            and (
                url := absolute_url(source[key], base)
                if key != "@id" or source[key].startswith("http")
                else None
            )
        ),
        None,
    )
    url_field = profile.by_concept.get("url")
    if link and not (url_field and data.get(url_field.name) == link):
        data["_url"] = link
    return RecordDraft(profile.spec.entity, data, method, confidence)


def _join_same(drafts: list[RecordDraft]) -> list[RecordDraft]:
    """The same item is often published as JSON-LD and as microdata."""
    out: list[RecordDraft] = []
    for draft in drafts:
        twin = next((other for other in out if _same(draft.data, other.data)), None)
        if twin is None:
            out.append(draft)
        else:
            for key, value in draft.data.items():
                twin.data.setdefault(key, value)
            twin.confidence = max(twin.confidence, draft.confidence)
    return out


def _same(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    shared = [key for key in left.keys() & right.keys() if isinstance(left[key], str)]
    if left.get("_url") and right.get("_url") and left["_url"] != right["_url"]:
        return False
    equal = sum(1 for key in shared if tokens(left[key][:200]) == tokens(str(right[key])[:200]))
    return bool(shared) and equal >= max(1, len(shared) * 0.7)


def _about_page(draft: RecordDraft, doc: PageDocument) -> bool:
    """One item on a page is what the page is about, unless its own address is a different page."""
    from omniscrape.net.urls import normalize_url

    link = draft.data.get("_url")
    if not isinstance(link, str):
        return True
    if normalize_url(link) == normalize_url(doc.url):
        return True
    canonical = prepare(doc).fast.css_first('link[rel="canonical"]')
    target = absolute_url(canonical.attributes.get("href"), doc.url) if canonical else None
    if target and normalize_url(target) == normalize_url(link):
        return True
    heading = prepare(doc).fast.css_first("h1")
    words = tokens(heading.text()[:200]) if heading else ()
    return bool(words) and any(
        isinstance(value, str) and tokens(value[:200]) == words for value in draft.data.values()
    )


def _from_state(name: str, value: Any, profile: SchemaProfile, base: str) -> list[RecordDraft]:
    """State blobs also hold menus, users and settings, so only clear matches count."""
    mapped = best_mapped(find_arrays(value), profile, base, limit=MAX_ITEMS)
    drafts = []
    if mapped:
        for item, found, confidence in mapped[1]:
            if _solid(profile, found):
                drafts.append(
                    _draft(profile, found, item, "embedded_json", round(confidence * 0.95, 3), base)
                )
    if drafts:
        return drafts
    single: tuple[float, RecordDraft] | None = None
    queue: list[tuple[Any, int]] = [(value, 0)]
    for node, depth in queue:
        if len(queue) > 3000:
            break
        if isinstance(node, dict):
            if len(node) >= 3:
                found = map_object(node, profile, base) if len(node) <= 200 else {}
                confidence = judge(profile, {key: item.score for key, item in found.items()}, strict=True)
                if (
                    confidence
                    and _solid(profile, found)
                    and (single is None or confidence * len(found) > single[0])
                ):
                    single = (
                        confidence * len(found),
                        _draft(profile, found, node, "embedded_json", round(confidence * 0.95, 3), base),
                    )
            if depth < 8:
                queue.extend(
                    (child, depth + 1)
                    for child in list(node.values())[:200]
                    if isinstance(child, (dict, list))
                )
        elif isinstance(node, list) and depth < 8:
            queue.extend((child, depth + 1) for child in node[:20] if isinstance(child, (dict, list)))
    return [single[1]] if single else []


def _solid(profile: SchemaProfile, found: Mapping[str, Found]) -> bool:
    specific = [fp for fp in profile.specific if fp.name in found and found[fp.name].score >= 0.6]
    share = len(found) / len(profile.fields)
    return share >= 0.5 and len(specific) >= min(2, len(profile.specific))


# Lists that build the page rather than fill it: menus, translations, settings. Every page of a site carries them.
_FURNITURE = frozenset(
    [
        "nav", "navbar", "navigation", "menu", "submenu", "header", "footer", "breadcrumb", "sidebar", "translation", "message", "locale", "language",
        "i18n", "config", "setting", "feature", "flag", "experiment", "ad", "advert", "script", "stylesheet", "seo", "meta", "tracking", "analytics",
        "cookie", "consent", "social",
    ]
)  # fmt: skip
# Pieces of a formatted text, as editors store it: {"type": "paragraph", "content": [...]}. The article reader has the text already.
_TEXT_PIECES = frozenset(
    [
        "paragraph", "text", "heading", "subheading", "media", "image", "photo", "link", "ad", "list", "listitem", "quote", "blockquote", "embed", "br",
        "linebreak", "divider", "html", "block", "span", "table", "tablerow", "tablecell", "inline_newsletter", "newsletter", "byline", "video",
    ]
)  # fmt: skip


def _is_furniture(name: str, array: RecordArray) -> bool:
    if any(
        not _FURNITURE.isdisjoint(tokens(part))
        for part in re.split(r"[.\[\]:]+", f"{name}.{array.path}")
        if part
    ):
        return True
    pieces = sum(
        str(item.get("type") or item.get("nodeType") or item.get("_type") or item.get("kind") or "")
        .lower()
        .replace("-", "")
        .replace("_", "")
        in _TEXT_PIECES
        and any(
            isinstance(item.get(key), (list, dict, str))
            for key in ("content", "data", "children", "value", "text", "attrs")
        )
        for item in array.items[:50]
    )
    return pieces * 2 >= len(array.items[:50])


def _generic_records(doc: PageDocument) -> list[RecordDraft]:
    drafts = []
    for item in read_items(doc):
        data = {
            str(key).lstrip("@"): value
            for key, value in item.data.items()
            if key not in ("@context", "@type")
        }
        if data:
            drafts.append(
                RecordDraft(
                    "structured",
                    {"_format": item.format, "_type": item.type or None, **scrub(data, text=html_to_text)},
                    item.format,
                    0.95,
                )
            )
    if graph := read_opengraph(doc):
        drafts.append(
            RecordDraft(
                "structured",
                {"_format": "opengraph", "_type": graph.type or None, **scrub(graph.data)},
                "opengraph",
                0.9,
            )
        )
    for name, value in read_embedded_json(doc):
        arrays = [
            array
            for array in find_arrays(value)
            if array.score >= 8 and len(array.items) >= 2 and not _is_furniture(name, array)
        ]
        if not arrays:
            continue
        for item in arrays[0].items[:500]:
            drafts.append(
                RecordDraft(
                    "structured",
                    {
                        "_format": "embedded_json",
                        "_type": f"{name}:{arrays[0].path}"[:200],
                        **scrub(item, depth=5),
                    },
                    "embedded_json",
                    0.7,
                )
            )
    return drafts[:MAX_ITEMS]
