"""Entry points for reading HTML pages. Pure CPU, no network and no database: safe to call in a thread.

How custom records are found, first success wins:
1. selectors given in the schema (CSS or XPath), 2. tables whose headers match the fields, 3. repeated blocks,
4. the page itself as one record. A detail page that also shows a list yields both.

Every record of a list carries `_url`, the address of the item's own page, unless a field of the schema already holds it.
`validate.dedupe_keys` uses it to join a list entry with its detail page. A salary or date is returned as printed;
`validate.normalize_record` converts it.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any

from omniscrape.contracts import LinkInfo, PageDocument, RecordDraft, SchemaSpec
from omniscrape.enums import ErrorClass
from omniscrape.extraction.article import extract_article
from omniscrape.extraction.comments import extract_comments
from omniscrape.extraction.detail import canonical_url, extract_detail
from omniscrape.extraction.dom import dom_of, prepare
from omniscrape.extraction.links import base_url, read_links
from omniscrape.extraction.media import extract_media_records, probe_media, read_captions
from omniscrape.extraction.repeated import extract_repeated
from omniscrape.extraction.restrictions import find_restriction, infinite_scroll_signs, javascript_signs
from omniscrape.extraction.schema_match import SchemaProfile, compile_schema
from omniscrape.extraction.selectors import extract_with_selectors
from omniscrape.extraction.structured import extract_structured_records, read_items
from omniscrape.extraction.tables import extract_table_records, extract_table_rows
from omniscrape.extraction.text import absolute_url, clean, clean_block, unique

MAX_PAGE_TEXT = 500_000


@dataclass
class PageAnalysis:
    title: str | None = None
    description: str | None = None
    canonical_url: str | None = None
    language: str | None = None
    hierarchy: list[dict[str, Any]] = field(default_factory=list)  # [{level, text}]
    links: list[LinkInfo] = field(default_factory=list)
    internal_links: int = 0
    external_links: int = 0
    text: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    next_page_urls: list[str] = field(default_factory=list)
    restriction: ErrorClass | None = None
    needs_javascript: bool = False
    infinite_scroll: bool = False


def analyze_page(doc: PageDocument, *, scope_domain: Callable[[str], bool]) -> PageAnalysis:
    """What a page is, what it links to, and whether its content can be read as it is."""
    prepare(doc)
    fast = doc.fast
    metas = _metas(doc)
    title_node = fast.css_first("title")
    heading = fast.css_first("h1")
    title = (
        clean(title_node.text() if title_node else "", 500)
        or metas.get("og:title")
        or clean(heading.text(deep=True) if heading else "", 500)
    )
    page_links = read_links(doc, scope_domain)
    restriction = find_restriction(doc)
    needs_javascript, reasons = (False, []) if restriction else javascript_signs(doc)
    scrolls, _ = infinite_scroll_signs(doc)
    text = visible_text(doc)
    canonical = fast.css_first('link[rel="canonical"]')
    root = fast.css_first("html")
    language = clean(
        (root.attributes.get("lang") if root else None)
        or metas.get("content-language")
        or metas.get("og:locale"),
        20,
    ).replace("_", "-")
    analysis = PageAnalysis(
        title=title or None,
        description=metas.get("description") or metas.get("og:description"),
        canonical_url=absolute_url(canonical.attributes.get("href"), doc.url) if canonical else None,
        language=language or None,
        hierarchy=_hierarchy(doc),
        links=page_links.links,
        internal_links=page_links.internal,
        external_links=page_links.external,
        text=text,
        metadata=_metadata(doc, metas, text, page_links.nofollow, reasons),
        next_page_urls=[] if restriction else page_links.next_pages,
        restriction=restriction,
        needs_javascript=needs_javascript,
        infinite_scroll=scrolls,
    )
    return analysis


def visible_text(doc: PageDocument) -> str:
    """Text a reader sees, one line per block. Used for hashing and search."""
    return dom_of(doc).root.block_text(MAX_PAGE_TEXT)


def _metas(doc: PageDocument) -> dict[str, str]:
    out: dict[str, str] = {}
    for node in doc.fast.css("meta[name], meta[property], meta[http-equiv]")[:500]:
        attributes = node.attributes
        name = clean(
            attributes.get("property") or attributes.get("name") or attributes.get("http-equiv"), 100
        ).lower()
        value = clean(attributes.get("content"), 3000)
        if name and value:
            out.setdefault(name, value)
    return out


def _hierarchy(doc: PageDocument) -> list[dict[str, Any]]:
    out = []
    for node in doc.fast.css("h1, h2, h3, h4, h5, h6")[:300]:
        text = clean(node.text(deep=True, separator=" "), 300)
        if text:
            out.append({"level": int(node.tag[1]), "text": text})
    return out


def _metadata(
    doc: PageDocument, metas: dict[str, str], text: str, nofollow: int, reasons: list[str]
) -> dict[str, Any]:
    groups: dict[str, dict[str, str]] = {"open_graph": {}, "twitter": {}, "article": {}}
    plain: dict[str, Any] = {}
    for name, value in metas.items():
        prefix, _, rest = name.partition(":")
        group = {"og": "open_graph", "twitter": "twitter", "article": "article"}.get(prefix)
        if group and rest:
            groups[group][rest] = value
        elif name in (
            "author",
            "keywords",
            "robots",
            "generator",
            "theme-color",
            "viewport",
            "application-name",
            "copyright",
            "publisher",
            "date",
            "dc.creator",
            "dc.date",
            "refresh",
        ):
            plain[name.replace("-", "_").replace(".", "_")] = value
    icon = doc.fast.css_first('link[rel~="icon"]')
    alternates = {
        clean(node.attributes.get("hreflang"), 20): url
        for node in doc.fast.css('link[rel="alternate"][hreflang]')[:100]
        if (url := absolute_url(node.attributes.get("href"), doc.url))
    }
    types = unique(item.type for item in read_items(doc))[:30]
    data = {
        **plain,
        **{name: values for name, values in groups.items() if values},
        "favicon": absolute_url(icon.attributes.get("href"), doc.url) if icon else None,
        "alternates": alternates or None,
        "structured_types": types or None,
        "word_count": len(text.split()),
        "images": len(doc.fast.css("img")),
        "forms": len(doc.fast.css("form")) or None,
        "nofollow_links": nofollow or None,
        "javascript_reasons": reasons or None,
    }
    return {key: value for key, value in data.items() if value is not None}


def extract_content(
    doc: PageDocument, schema: SchemaSpec | None, data_types: Collection[str]
) -> list[RecordDraft]:
    """Records from the page's visible content. Handles the data types custom, articles, tables and comments."""
    prepare(doc)
    records: list[RecordDraft] = []
    if "custom" in data_types and schema:
        records += extract_custom(doc, schema)
    if "articles" in data_types:
        records += extract_article(doc)
    if "tables" in data_types:
        # Where the fields are named, the rows of their table would come twice. In a crawl of everything the schema is a guess,
        # and the rows also hold the columns it lacks.
        named = "custom" in data_types and "articles" not in data_types
        records += extract_table_rows(doc, schema if named else None, base_url(doc))
    if "comments" in data_types:
        records += extract_comments(doc)
    return _finish(records, doc)


def extract_custom(doc: PageDocument, schema: SchemaSpec) -> list[RecordDraft]:
    profile = compile_schema(schema)
    base = base_url(doc)
    if schema.item_selector or any(field.selector for field in schema.fields):
        chosen = extract_with_selectors(doc, profile, base)
        if chosen or schema.item_selector:
            return _ordered(chosen, profile)
    listed, nodes = extract_table_records(doc, schema, base)
    if len(listed) < 2:
        blocks, block_nodes = extract_repeated(dom_of(doc), profile, base)
        if len(blocks) >= len(listed):
            listed, nodes = blocks, block_nodes
    single = extract_detail(doc, profile, base, nodes)
    if 1 <= len(listed) <= _FEW:
        # The boxes beside one thing look like a short list: "Links", "Metadata", "Files". The page as a whole knows more.
        whole = extract_detail(doc, profile, base)
        known = _filled(whole, profile)
        average = sum(_filled(record, profile) for record in listed) / len(listed)
        if (
            whole
            and whole.confidence >= 0.7
            and known >= 4
            and known > _filled(single, profile)
            and known > average + 1
        ):
            return _ordered([whole], profile)
    if (
        single
        and len(listed) == 1
        and single.confidence >= 0.7
        and _filled(single, profile) > _filled(listed[0], profile) + 1
    ):
        listed = []  # one lone block beside the thing itself is a part of it
    return _ordered([single, *listed] if single else listed, profile)


_FEW = 12


def _filled(record: RecordDraft | None, profile: SchemaProfile) -> int:
    return sum(record.data.get(fp.name) not in (None, "", []) for fp in profile.fields) if record else 0


def _ordered(records: list[RecordDraft], profile: SchemaProfile) -> list[RecordDraft]:
    """Fields in the order the schema lists them."""
    names = [fp.name for fp in profile.fields]
    for record in records:
        record.data = {
            **{name: record.data[name] for name in names if name in record.data},
            **{key: value for key, value in record.data.items() if key not in names},
        }
    return records


def _finish(records: list[RecordDraft], doc: PageDocument) -> list[RecordDraft]:
    for record in records:
        record.source_url = record.source_url or doc.url
    return records


def extract_structured(doc: PageDocument, schema: SchemaSpec | None) -> list[RecordDraft]:
    """Records from JSON-LD, microdata, RDFa, OpenGraph and embedded JSON."""
    prepare(doc)
    records = extract_structured_records(doc, schema, base_url(doc))
    return _finish(_ordered(records, compile_schema(schema)) if schema else records, doc)


def extract_media(doc: PageDocument) -> list[RecordDraft]:
    """One record per image, video and audio file. Videos list their caption tracks under `captions`."""
    prepare(doc)
    return _finish(extract_media_records(doc, base_url(doc)), doc)


def parse_media_probe(
    url: str, content_type: str, head: bytes, total_size: int | None = None
) -> dict[str, Any]:
    """Format, dimensions, duration, EXIF and ID3 tags from the first bytes of a media file."""
    return probe_media(url, content_type, head, total_size)


def parse_captions(text: str) -> dict[str, Any]:
    """{transcript, cue_count, duration_seconds} of a VTT or SRT file."""
    return read_captions(text)


__all__ = [
    "PageAnalysis",
    "analyze_page",
    "canonical_url",
    "clean_block",
    "extract_content",
    "extract_media",
    "extract_structured",
    "parse_captions",
    "parse_media_probe",
    "visible_text",
]
