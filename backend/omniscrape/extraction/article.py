"""Articles, news, blog posts and documentation pages, read with trafilatura.

trafilatura answers for any page with text, so a page first has to look like one article: article metadata, a byline or
date, and paragraphs that belong together. Index pages and shops don't pass.
"""

from __future__ import annotations

import re
from typing import Any

from omniscrape.contracts import PageDocument, RecordDraft
from omniscrape.extraction import values
from omniscrape.extraction.detail import canonical_url, declared_families, main_heading, main_text
from omniscrape.extraction.dom import CONTENT, Dom, Node, dom_of, prepare
from omniscrape.extraction.schema_match import name_of
from omniscrape.extraction.structured import read_json_ld
from omniscrape.extraction.text import MAX_TEXT, absolute_url, clean, clean_block, tokens, unique

_ARTICLE_TYPES = frozenset(
    [
        "article",
        "newsarticle",
        "blogposting",
        "techarticle",
        "scholarlyarticle",
        "reportagenewsarticle",
        "opinionnewsarticle",
        "analysisnewsarticle",
        "backgroundnewsarticle",
        "reviewnewsarticle",
        "report",
        "howto",
        "socialmediaposting",
        "advertisercontentarticle",
    ]
)
_OTHER_TYPES = frozenset(["product", "jobposting", "event", "recipe", "collectionpage", "searchresultspage"])
_BYLINE = re.compile(r"(?:^|[\s_-])(?:byline|author|posted-by|writer)(?:$|[\s_-])", re.I)
_MAX_HTML = 1_500_000


def extract_article(doc: PageDocument) -> list[RecordDraft]:
    dom = dom_of(doc)
    linked = next((item.data for item in read_json_ld(doc) if item.type.lower() in _ARTICLE_TYPES), None)
    score = article_score(doc, dom, linked)
    if score < 2:
        return []
    text, meta = _trafilatura(doc)
    if len(text) < 200:
        fallback = main_text(dom, limit=MAX_TEXT)
        text = fallback if len(fallback) > len(text) else text
    if len(text) < 200:
        return []
    tags = _meta(doc)
    heading = main_heading(dom)
    linked = linked or {}
    title = (
        clean(heading.text(400) if heading else "")
        or clean(name_of(linked.get("headline")))
        or clean(meta.get("title"))
        or tags.get("og:title", "")
    )
    first, _, rest = text.partition("\n")
    if rest and tokens(first) == tokens(title):
        text = rest.strip()
    published = (
        _date(linked.get("datePublished"))
        or _date(tags.get("article:published_time"))
        or _date(meta.get("date"))
        or _visible_date(dom)
    )
    modified = _date(linked.get("dateModified")) or _date(tags.get("article:modified_time"))
    language = (
        clean(prepare(doc).tree.get("lang"), 20).split("-")[0].lower()
        or clean(meta.get("language"), 20)
        or None
    )
    image = tags.get("og:image") or meta.get("image")
    data: dict[str, Any] = {
        "title": title or None,
        "author": _author(linked, tags, dom, meta),
        "date": published,
        "date_modified": modified,
        "language": language,
        "summary": clean(
            name_of(linked.get("description"))
            or tags.get("og:description")
            or tags.get("description")
            or meta.get("description"),
            1000,
        )
        or None,
        "text": text[:MAX_TEXT],
        "word_count": len(text.split()),
        "site_name": clean(
            tags.get("og:site_name") or name_of(linked.get("publisher")) or meta.get("sitename"), 200
        )
        or None,
        "tags": _tags(linked, tags, meta),
        "image": absolute_url(image, doc.url) if isinstance(image, str) else None,
        "url": canonical_url(doc) or doc.url,
    }
    confidence = min(
        0.95, 0.5 + 0.08 * score + (0.05 if data["author"] else 0) + (0.05 if data["date"] else 0)
    )
    return [
        RecordDraft(
            "article",
            {key: value for key, value in data.items() if value not in (None, "", [])},
            "trafilatura",
            round(confidence, 3),
            doc.url,
            True,
        )
    ]


def article_score(doc: PageDocument, dom: Dom, linked: dict[str, Any] | None) -> float:
    """Evidence that the page is one article. 2 or more is enough."""
    tags = _meta(doc)
    score = 2.0 if linked else 0.0
    if tags.get("og:type", "").lower().startswith("article"):
        score += 1.5
    if tags.get("article:published_time"):
        score += 1
    paragraphs = length = 0
    articles: list[Node] = []
    byline = dated = False
    for node in dom.root.walk():
        if node.region != CONTENT:
            continue
        if node.tag == "article":
            articles.append(node)
        elif node.tag == "p" and node.size >= 80 and node.linked < node.size * 0.5:
            paragraphs += 1
            length += node.size
        elif node.tag == "time":
            dated = True
        if node.klass and node.size < 200 and _BYLINE.search(node.klass):
            byline = True
    if paragraphs >= 3 or length > 1200:
        score += 1
    if length > 1500:
        score += 0.5
    if main_heading(dom) is not None and paragraphs >= 2:
        score += 0.5
    if len(articles) == 1 and articles[0].size > 500:
        score += 1
    score += 0.5 * byline + 0.5 * dated
    if not linked and (
        tags.get("og:type", "").lower().startswith("product")
        or declared_families(doc) & {"product", "job", "event", "property", "book"}
    ):
        score -= 2  # a product with a long description and dated reviews
    top = [node for node in articles if not any(up.tag == "article" for up in node.ancestors())]
    if len(top) >= 3:  # an index of teasers
        score -= 3 if max(node.size for node in top) < sum(node.size for node in top) * 0.6 else 0
    if length < 400:
        score -= 1.5
    if dom.root.linked > dom.root.size * 0.6:
        score -= 1
    if not linked and {item.type.lower() for item in read_json_ld(doc)} & _OTHER_TYPES:
        score -= 2
    return score


def _trafilatura(doc: PageDocument) -> tuple[str, dict[str, Any]]:
    from trafilatura import bare_extraction

    source = doc.html
    if len(source) > _MAX_HTML:  # mostly scripts; the visible tree is what matters
        source = str(doc.fast.html or "")[:_MAX_HTML]
    try:
        result = bare_extraction(
            source,
            url=doc.url,
            with_metadata=True,
            include_comments=False,
            include_tables=True,
            favor_precision=True,
            no_fallback=len(source) > 600_000,
        )
    except Exception:  # third-party heuristics on hostile input
        return "", {}
    if result is None:
        return "", {}
    data = result if isinstance(result, dict) else result.as_dict()
    return clean_block(data.get("text")), data


def _meta(doc: PageDocument) -> dict[str, str]:
    cached = doc.__dict__.get("_omni_meta")
    if cached is None:
        cached = {}
        for node in prepare(doc).fast.css("meta[name], meta[property]")[:500]:
            name = (node.attributes.get("property") or node.attributes.get("name") or "").lower()
            value = clean(node.attributes.get("content"), 3000)
            if name and value:
                cached.setdefault(name, value)
        doc.__dict__["_omni_meta"] = cached
    return cached


def _author(linked: dict[str, Any], tags: dict[str, str], dom: Dom, meta: dict[str, Any]) -> str | None:
    found = (
        clean(name_of(linked.get("author")), 200)
        or tags.get("author")
        or (tags.get("article:author") if "/" not in tags.get("article:author", "/") else "")
    )
    if not found:
        for node in dom.root.walk():
            if (
                node.region == CONTENT
                and 2 < node.size <= 80
                and (
                    node.get("rel") == "author"
                    or node.get("itemprop") == "author"
                    or _BYLINE.search(node.klass)
                )
            ):
                text = re.split(
                    r"\s*[|·•]\s*|\s+on\s+(?=[A-Z\d])",
                    re.sub(
                        r"^(?:(?:written|posted|published)\s)?(?:by|von|par|por)\b:?\s*",
                        "",
                        node.text(100),
                        flags=re.I,
                    ),
                )[0]
                if text and not values.is_date(text) and len(text.split()) <= 6:
                    found = text
                    break
    if not found:
        found = clean(meta.get("author"), 200)
    return found if found and not found.startswith("http") else None


def _visible_date(dom: Dom) -> str | None:
    for node in dom.root.walk():
        if (
            node.region == CONTENT
            and node.tag == "time"
            and (found := _date(node.get("datetime") or node.text(60)))
        ):
            return found
    return None


def _date(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    found = values.parse_date(value)
    return found.iso if found else None


def _tags(linked: dict[str, Any], tags: dict[str, str], meta: dict[str, Any]) -> list[str]:
    keywords = linked.get("keywords") or tags.get("keywords") or meta.get("tags") or []
    parts = keywords if isinstance(keywords, list) else str(keywords).split(",")
    return unique(clean(part, 80) for part in parts if isinstance(part, str))[:30]
