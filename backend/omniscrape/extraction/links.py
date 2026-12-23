"""Links of a page: address, text, kind, and which ones lead to the next page of a list."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlsplit

from omniscrape.contracts import LinkInfo, PageDocument
from omniscrape.extraction.dom import prepare
from omniscrape.extraction.kinds import extension_kind
from omniscrape.extraction.text import absolute_url, clean, unique

MAX_LINKS = 5000
_PAGE_PARAMS = frozenset(
    [
        "page",
        "p",
        "pg",
        "paged",
        "pagenum",
        "page_num",
        "pagenumber",
        "page_number",
        "pageno",
        "currentpage",
        "seite",
        "pagina",
        "start",
        "offset",
        "from",
        "skip",
    ]
)
_OFFSET_PARAMS = frozenset(["start", "offset", "from", "skip"])
_PAGE_PATH = re.compile(
    r"/(?:page|p|seite|pagina)[/-]?(\d{1,5})(?:/|\.html?|$)|[-_]page[-_]?(\d{1,5})(?:/|\.html?|$)", re.I
)
_NEXT_TEXT = re.compile(
    r"^\W*(?:next(?:\s(?:page|\d+|results?))?|older(?:\s(?:posts|entries))?|more results|load more(?:\s\w+)?|show more(?:\s(?:results|jobs|products|items))?|weiter|nächste(?:\sseite)?|suivante?|page suivante|siguiente|próxima?|avanti|successiv[oa]|volgende)\W*$",
    re.I,
)
_ARROW = re.compile(r"^\s*(?:»|›|>|>>|→|&gt;|⟩|❯)\s*$")
_PAGER = re.compile(
    r"(?:^|[\s_-])(?:pag(?:er|ination|inator|e-numbers|enavi|inate)|page-?nav(?:igation)?|pages)(?:$|[\s_-])",
    re.I,
)
_NEXT_CLASS = re.compile(r"(?:^|[\s_-])next(?:$|[\s_-])", re.I)
_DISABLED = re.compile(r"(?:^|[\s_-])disabled(?:$|[\s_-])", re.I)
_API_PATH = re.compile(
    r"/(?:api|rest|wp-json|graphql|odata)(?:/|$)|/v\d{1,2}/|\.(?:json|xml|rss|atom|geojson|ndjson)$|/(?:feed|rss|atom)/?$|/(?:openapi|swagger)[\w.-]{0,20}$",
    re.I,
)
_CAROUSEL = re.compile(r"carousel|slider|slick|swiper|gallery|lightbox", re.I)


@dataclass(slots=True)
class PageLinks:
    base: str
    links: list[LinkInfo] = field(default_factory=list)
    next_pages: list[str] = field(default_factory=list)
    internal: int = 0
    external: int = 0
    nofollow: int = 0


def base_url(doc: PageDocument) -> str:
    """The page's <base href> when it is usable, else its own address."""
    node = prepare(doc).fast.css_first("base[href]")
    return (absolute_url(node.attributes.get("href"), doc.url) if node else None) or doc.url


def page_number(url: str) -> int | None:
    """Page number in an address: ?page=3, /page/3. Offsets count too, scaled by nothing."""
    parts = urlsplit(url)
    for key, value in parse_qsl(parts.query)[:50]:
        if key.lower() in _PAGE_PARAMS and value.isdigit() and len(value) <= 7:
            return int(value)
    match = _PAGE_PATH.search(parts.path)
    return int(match[1] or match[2]) if match else None


def _without_page(url: str) -> str:
    parts = urlsplit(url)
    query = "&".join(
        sorted(f"{k}={v}" for k, v in parse_qsl(parts.query)[:50] if k.lower() not in _PAGE_PARAMS)
    )
    return f"{parts.netloc.lower().removeprefix('www.')}{_PAGE_PATH.sub('/', parts.path).rstrip('/')}?{query}"


def classify_link(url: str) -> str:
    path = urlsplit(url).path
    kind = extension_kind(path)
    if kind:
        return kind
    return "api" if _API_PATH.search(path) else "page"


def read_links(doc: PageDocument, scope_domain: Callable[[str], bool]) -> PageLinks:
    prepare(doc)
    base = base_url(doc)
    out = PageLinks(base)
    here = doc.url.split("#")[0]
    current = page_number(here)
    family = _without_page(here)
    seen: dict[tuple[str, str], LinkInfo] = {}
    strong: list[str] = []
    weak: list[str] = []
    numbered: list[tuple[int, str]] = []
    for node in doc.fast.css("a[href], area[href], link[rel][href]"):
        attributes = node.attributes
        url = absolute_url(attributes.get("href"), base)
        if not url:
            continue
        rel = clean(attributes.get("rel"), 100).lower()
        rels = rel.split()
        if node.tag == "link":
            if "next" in rels:
                strong.append(url)
                _add(out, seen, LinkInfo(url, "", rel, "pagination"))
            elif "alternate" in rels and re.search(r"rss|atom|json|xml", attributes.get("type") or "", re.I):
                _add(out, seen, LinkInfo(url, clean(attributes.get("title"), 200), rel, "api"))
            elif rels and rels[0] in ("service-desc", "service-doc", "api"):
                _add(out, seen, LinkInfo(url, "", rel, "api" if rels[0] != "service-doc" else "page"))
            continue
        text = clean(node.text(deep=True, separator=" "), 300) or clean(
            attributes.get("aria-label") or attributes.get("title"), 300
        )
        if not text and (image := node.css_first("img[alt]")):
            text = clean(image.attributes.get("alt"), 300)
        kind = classify_link(url)
        plain = url.split("#")[0]
        if plain != here:
            number = page_number(plain)
            same = number is not None and _without_page(plain) == family
            label = clean(attributes.get("aria-label"), 100)
            own_class = f"{attributes.get('class') or ''} {attributes.get('id') or ''}"
            if _DISABLED.search(own_class) or _CAROUSEL.search(own_class):
                same = False
            elif "next" in rels and (
                same
                or _NEXT_TEXT.match(text)
                or _ARROW.match(text)
                or _NEXT_TEXT.match(label)
                or number is not None
            ):
                strong.append(url)
                kind = "pagination"
            elif (
                _NEXT_TEXT.match(text)
                or _NEXT_TEXT.match(label)
                or ((_ARROW.match(text) or _NEXT_CLASS.search(own_class)) and (same or _in_pager(node)))
            ):
                (strong if same or _in_pager(node) else weak).append(url)
                kind = "pagination"
            if (
                same
                and number is not None
                and (
                    kind == "pagination"
                    or text.isdigit()
                    or _in_pager(node)
                    or re.search(r"\bpage \d+", label, re.I)
                )
            ):
                kind = "pagination"
                numbered.append((number, url))
        _add(out, seen, LinkInfo(url, text, rel, kind))  # type: ignore[arg-type]
        if "nofollow" in rels:
            out.nofollow += 1
        if len(out.links) >= MAX_LINKS:
            break
    for link in out.links:
        if scope_domain(link.url):
            out.internal += 1
        else:
            out.external += 1
    reached = current if current is not None else 1
    if _offsets(here, numbered):
        reached = current or 0
    later = sorted((number, url) for number, url in numbered if number > reached)
    first = strong or ([later[0][1]] if later else []) or weak
    out.next_pages = [url for url in unique([*first[:2], *(url for _, url in later)]) if scope_domain(url)][
        :50
    ]
    return out


def _offsets(here: str, numbered: list[tuple[int, str]]) -> bool:
    keys = Counter(key.lower() for _, url in numbered[:20] for key, _ in parse_qsl(urlsplit(url).query)[:20])
    return any(keys[name] for name in _OFFSET_PARAMS)


def _in_pager(node: object) -> bool:
    current = node
    for _ in range(5):
        current = getattr(current, "parent", None)
        if current is None:
            return False
        attributes = current.attributes
        names = f"{attributes.get('class') or ''} {attributes.get('id') or ''} {attributes.get('data-testid') or ''}"
        if _PAGER.search(names) or re.search(
            r"pagination|page navigation", attributes.get("aria-label") or "", re.I
        ):
            return True
    return False


def _add(out: PageLinks, seen: dict[tuple[str, str], LinkInfo], link: LinkInfo) -> None:
    """One entry per address. The longest text and the more telling kind win."""
    key = (link.url, "")
    known = seen.get(key)
    if known is None:
        seen[key] = link
        out.links.append(link)
        return
    if len(link.text) > len(known.text):
        known.text = link.text
    if known.kind == "page" and link.kind != "page":
        known.kind = link.kind
    if link.rel and not known.rel:
        known.rel = link.rel
