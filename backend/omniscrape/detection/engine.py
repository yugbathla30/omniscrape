"""Work out what kind of website an address leads to, and how to read it.

`inspect_site` makes the requests, `classify` turns what came back into a SiteProfile. Every trait carries its evidence in
words. When the site can't be read, `failure` says why and names a permitted alternative.
"""

from __future__ import annotations

import asyncio
import re
import zlib
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit

from omniscrape.contracts import FetchResult, PageDocument, Signal, SiteProfile, SiteTrait
from omniscrape.enums import BotType, ErrorClass
from omniscrape.errors import FetchError, advice_for
from omniscrape.extraction import values
from omniscrape.extraction.apis import find_api_endpoints
from omniscrape.extraction.kinds import document_kind
from omniscrape.extraction.pipeline import PageAnalysis, analyze_page
from omniscrape.extraction.restrictions import infinite_scroll_signs, javascript_signs
from omniscrape.extraction.structured import read_embedded_json, read_items, read_opengraph
from omniscrape.extraction.text import absolute_url, clean, shorten, unique

if TYPE_CHECKING:
    from omniscrape.net.fetcher import SafeFetcher
    from omniscrape.net.robots import RobotsRules

MAX_SITEMAP_FILES = 60
MAX_SITEMAP_BYTES = 60 * 1024 * 1024  # unpacked; the protocol allows 50 MB
_SITEMAP_GUESSES = ("/sitemap.xml", "/sitemap_index.xml")
_HTML_TYPES = ("text/html", "application/xhtml+xml")
_DATA_TYPES = re.compile(r"json|xml|rss|atom")
_DATA_FILE = re.compile(r"\.(?:json|geojson|ndjson)$", re.I)

_BUSINESS_TYPES = frozenset(
    [
        "JobPosting",
        "Product",
        "Offer",
        "Event",
        "Article",
        "NewsArticle",
        "BlogPosting",
        "Recipe",
        "Person",
        "LocalBusiness",
        "Restaurant",
        "Store",
        "Book",
        "Movie",
        "Course",
        "Review",
        "FAQPage",
        "HowTo",
        "VideoObject",
        "SoftwareApplication",
        "RealEstateListing",
        "Apartment",
        "Hotel",
        "Dataset",
    ]
)

_TECHNOLOGIES: tuple[tuple[str, str], ...] = (
    ("WordPress", r"/wp-content/|/wp-includes/|<meta[^>]{0,80}content=[\"']WordPress"),
    ("WooCommerce", r"woocommerce"),
    ("Shopify", r"cdn\.shopify\.com|Shopify\.theme"),
    ("Magento", r"Magento_|/static/version\d+/frontend"),
    ("Drupal", r"/sites/default/files/|Drupal\.settings|drupal-settings-json"),
    ("Joomla", r"/media/jui/|content=[\"']Joomla"),
    ("Squarespace", r"static1\.squarespace\.com"),
    ("Wix", r"static\.wixstatic\.com|wix-warmup-data"),
    ("Webflow", r"data-wf-page|assets\.website-files\.com"),
    ("Next.js", r"/_next/static/|id=[\"']__NEXT_DATA__|self\.__next_f"),
    ("Nuxt", r"/_nuxt/|window\.__NUXT__"),
    ("Gatsby", r"___gatsby"),
    ("Remix", r"window\.__remixContext"),
    ("SvelteKit", r"data-sveltekit|/_app/immutable/"),
    ("Astro", r"astro-island|/_astro/"),
    (
        "React",
        r"data-reactroot|react(?:-dom)?(?:\.production)?(?:\.min)?\.js|/static/js/main\.[\w]{6,20}\.(?:chunk\.)?js",
    ),
    ("Vue", r"data-v-app|data-server-rendered|vue(?:\.runtime)?(?:\.global)?(?:\.prod)?(?:\.min)?\.js"),
    ("Angular", r"ng-version=|<app-root|ng-app="),
    ("jQuery", r"jquery[.-][\w.]{0,20}js"),
    ("htmx", r"\bhx-(?:get|post|trigger)=|htmx(?:\.min)?\.js"),
    ("Bootstrap", r"bootstrap(?:\.bundle)?(?:\.min)?\.(?:css|js)"),
    ("Cloudflare", r"/cdn-cgi/"),
    ("Google Tag Manager", r"googletagmanager\.com"),
)
_TECH_PATTERNS = tuple((name, re.compile(pattern, re.I)) for name, pattern in _TECHNOLOGIES)
_FRAMEWORKS = frozenset({"Next.js", "Nuxt", "Gatsby", "Remix", "SvelteKit", "React", "Vue", "Angular"})


@dataclass(slots=True)
class SitemapEntry:
    url: str
    lastmod: str | None = None  # ISO 8601
    changefreq: str | None = None
    priority: float | None = None


@dataclass(slots=True)
class _Scripts:
    count: int = 0
    inline_bytes: int = 0
    names: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- inspecting


async def inspect_site(url: str, fetcher: SafeFetcher) -> tuple[SiteProfile, PageDocument | None]:
    """Fetch the start page, robots.txt and sitemaps, and describe the site. Never raises for a site that can't be read."""
    try:
        robots: RobotsRules | None = await fetcher.robots_for(url)
    except FetchError:
        robots = None
    result: FetchResult | None = None
    error: FetchError | None = None
    try:
        result = await fetcher.fetch(url)
    except FetchError as exc:
        error = exc
    sitemaps: list[str] = []
    if error is None or error.error_class not in (
        ErrorClass.DNS,
        ErrorClass.SSRF_BLOCKED,
        ErrorClass.CONNECTION,
        ErrorClass.TLS,
        ErrorClass.TIMEOUT,
    ):
        sitemaps, _ = await discover_sitemaps(result.final_url if result else url, fetcher, robots, 2000)  # type: ignore[arg-type]
    doc = page_document(result) if result else None
    profile = await asyncio.to_thread(_classify_all, url, result, doc, robots, sitemaps, error)
    return profile, doc


def page_document(result: FetchResult) -> PageDocument | None:
    """The response as a page, or None when it is not HTML."""
    head = result.body[:2000].lstrip().lower()
    looks_html = head.startswith((b"<!doctype html", b"<html")) or b"<body" in head or b"<head" in head
    if result.content_type in _HTML_TYPES or (
        looks_html and result.content_type in ("", "text/plain", "application/octet-stream")
    ):
        return PageDocument(
            url=result.final_url, html=result.text, status_code=result.status_code, headers=result.headers
        )
    return None


def _classify_all(
    url: str,
    result: FetchResult | None,
    doc: PageDocument | None,
    robots: RobotsRules | None,
    sitemaps: list[str],
    error: FetchError | None,
) -> SiteProfile:
    analysis = analyze_page(doc, scope_domain=_same_site(doc.url)) if doc else None
    profile = classify(result, analysis, doc, robots=robots, sitemaps=sitemaps, error=error)
    profile.url = url
    if not result:
        profile.final_url = url
        profile.domain = profile.domain or _domain(url)
    return profile


def _domain(url: str) -> str:
    from omniscrape.net.urls import registrable_domain

    try:
        return registrable_domain(url)
    except Exception:  # an address so broken that it has no host
        return urlsplit(url).hostname or ""


def _same_site(page: str) -> Any:
    domain = _domain(page)
    return lambda url: _domain(url) == domain


# --------------------------------------------------------------------------- classifying


def classify(
    result: FetchResult | None,
    analysis: PageAnalysis | None,
    doc: PageDocument | None,
    *,
    robots: RobotsRules | None,
    sitemaps: Collection[str],
    error: FetchError | None = None,
) -> SiteProfile:
    """Describe a site from what was fetched. Works with any part missing."""
    url = (
        (result.url if result else None) or (doc.url if doc else None) or (error.url if error else None) or ""
    )
    final = (result.final_url if result else None) or (doc.url if doc else None) or url
    if doc and analysis is None:
        analysis = analyze_page(doc, scope_domain=_same_site(doc.url))
    profile = SiteProfile(
        url=url,
        final_url=final,
        domain=_domain(final) if final else "",
        status_code=(result.status_code if result else None)
        or (doc.status_code if doc else None)
        or (error.status_code if error else None),
        title=analysis.title if analysis else None,
        description=analysis.description if analysis else None,
        sitemap_urls=list(sitemaps)[:50],
        robots=_robots_info(robots, final),
    )
    if doc and analysis:
        _describe_page(profile, doc, analysis, result)
    elif result and error is None:
        _describe_file(profile, result)
    else:
        profile.traits = {
            name: Signal(detected=False, confidence=0.0, evidence=["The page could not be read"])
            for name in _ALL_TRAITS
        }
    _warn(profile, analysis, robots, result)
    profile.failure = _failure(profile, analysis, result, error)
    profile.strategy = _strategy(profile)
    profile.recommended_bots = _bots(profile, doc)
    return profile


_ALL_TRAITS: tuple[SiteTrait, ...] = (
    "static_html",
    "javascript_heavy",
    "single_page_app",
    "structured_data",
    "api_backed",
    "paginated",
    "infinite_scroll",
    "documents",
)


def _signal(score: float, evidence: list[str], otherwise: str) -> Signal:
    detected = score >= 0.5
    return Signal(
        detected=detected,
        confidence=round(min(0.99, score if detected else 1 - score), 2),
        evidence=evidence[:6] if evidence else [otherwise],
    )


def _describe_page(
    profile: SiteProfile, doc: PageDocument, analysis: PageAnalysis, result: FetchResult | None
) -> None:
    words = len(analysis.text.split())
    profile.technologies = _technologies(doc, result)
    scripts = _scripts(doc)
    needs_script, reasons = javascript_signs(doc)
    if analysis.restriction:
        needs_script, reasons = False, []
    profile.render_required = needs_script or analysis.needs_javascript
    frameworks = [name for name in profile.technologies if name in _FRAMEWORKS]
    traits: dict[SiteTrait, Signal] = {}

    if profile.render_required:
        traits["static_html"] = Signal(
            detected=False, confidence=0.95, evidence=reasons[:3] or ["The content is missing from the HTML"]
        )
    else:
        score = 0.95 if words >= 150 else 0.8 if words >= 40 else 0.55
        traits["static_html"] = _signal(
            0.0 if analysis.restriction else score,
            [f"{words} words of text are in the HTML the server sent"],
            "The page holds almost no text",
        )

    evidence = list(reasons)
    if frameworks:
        evidence.append(f"Built with {', '.join(frameworks)}")
    evidence.append(f"{scripts.count} scripts, {scripts.inline_bytes // 1024} KB of them inline")
    score = (
        0.95
        if profile.render_required
        else 0.65
        if frameworks and scripts.count >= 5
        else 0.6
        if scripts.count >= 25
        else 0.05
    )
    traits["javascript_heavy"] = _signal(score, evidence, "Few scripts")

    traits["single_page_app"] = _single_page_app(doc, profile, reasons, frameworks)
    traits["structured_data"] = _structured(doc)

    files = [k.url for k in analysis.links if k.kind == "api" and _DATA_FILE.search(urlsplit(k.url).path)]
    profile.api_endpoints = unique([*find_api_endpoints(doc), *files, *_header_endpoints(result)])[:40]
    calls = [
        f"The page uses or announces {shorten(urlsplit(address).path or address, 80)}"
        for address in profile.api_endpoints[:4]
    ]
    own = [
        address
        for address in profile.api_endpoints
        if not re.search(r"/(?:feed|rss|atom)|\.(?:rss|atom)$", urlsplit(address).path)
    ]
    traits["api_backed"] = _signal(
        0.85 if own else 0.55 if calls else 0.05, calls, "No data endpoints found in the page"
    )

    pages = analysis.next_page_urls
    numbered = [link for link in analysis.links if link.kind == "pagination"]
    evidence = [f"Next page: {shorten(_short(pages[0]), 90)}"] if pages else []
    if len(numbered) > 1:
        evidence.append(f"{len(numbered)} links to numbered pages")
    traits["paginated"] = _signal(
        0.92 if pages else 0.7 if len(numbered) > 1 else 0.05, evidence, "No links to further pages of a list"
    )

    scrolls, signs = infinite_scroll_signs(doc)
    traits["infinite_scroll"] = _signal(
        0.85 if scrolls else 0.05, signs, "No script loads more items while scrolling"
    )

    profile.document_links = unique(link.url for link in analysis.links if link.kind == "document")[:100]
    kinds: dict[str, int] = {}
    for link in profile.document_links:
        kind = (document_kind(link) or link.rsplit(".", 1)[-1][:5]).upper()
        kinds[kind] = kinds.get(kind, 0) + 1
    counted = [
        f"{count} {kind} file{'s' if count > 1 else ''} linked"
        for kind, count in sorted(kinds.items(), key=lambda item: -item[1])
    ]
    traits["documents"] = _signal(
        min(0.95, 0.75 + 0.05 * len(profile.document_links)) if profile.document_links else 0.05,
        counted,
        "No links to documents",
    )
    profile.traits = traits


def _describe_file(profile: SiteProfile, result: FetchResult) -> None:
    """The address leads straight to data or a document instead of a page."""
    traits = {
        name: Signal(detected=False, confidence=0.95, evidence=["The address is a file, not a page"])
        for name in _ALL_TRAITS
    }
    kind = document_kind(result.final_url, result.content_type)
    head = result.body[:200].lstrip()
    if _DATA_TYPES.search(result.content_type) or head[:1] in (b"{", b"["):
        traits["api_backed"] = Signal(
            detected=True,
            confidence=0.95,
            evidence=[f"The address answers with {result.content_type or 'JSON'}"],
        )
        profile.api_endpoints = [result.final_url]
    elif kind:
        traits["documents"] = Signal(
            detected=True, confidence=0.98, evidence=[f"The address is a {kind.upper()} file"]
        )
        profile.document_links = [result.final_url]
    profile.traits = traits  # type: ignore[assignment]


def _single_page_app(
    doc: PageDocument, profile: SiteProfile, reasons: list[str], frameworks: list[str]
) -> Signal:
    routes = sum(1 for node in doc.fast.css('a[href^="#/"], a[href*="/#/"]')[:50])
    empty = [reason for reason in reasons if "container" in reason]
    if profile.render_required and (empty or frameworks):
        return Signal(
            detected=True,
            confidence=0.93,
            evidence=[
                *(empty or reasons)[:2],
                *([f"Built with {', '.join(frameworks)}"] if frameworks else []),
            ],
        )
    if routes >= 3:
        return Signal(
            detected=True, confidence=0.8, evidence=[f"{routes} links use #/ routes inside one page"]
        )
    if profile.render_required:
        return Signal(detected=True, confidence=0.6, evidence=reasons[:2] or ["Scripts build the page"])
    note = (
        f"Built with {frameworks[0]}, but the server sends finished pages"
        if frameworks
        else "Links open separate pages from the server"
    )
    return Signal(detected=False, confidence=0.85, evidence=[note])


def _structured(doc: PageDocument) -> Signal:
    evidence = []
    score = 0.05
    for form, name in (("json_ld", "JSON-LD"), ("microdata", "Microdata"), ("rdfa", "RDFa")):
        types = unique(item.type or "untyped" for item in read_items(doc) if item.format == form)
        if types:
            evidence.append(f"{name}: {', '.join(types[:6])}")
            score = max(score, 0.95 if set(types) & _BUSINESS_TYPES else 0.75)
    blobs = unique(name for name, _ in read_embedded_json(doc))
    if blobs:
        evidence.append(f"JSON in scripts: {', '.join(blobs[:4])}")
        score = max(score, 0.7)
    if graph := read_opengraph(doc):
        evidence.append(f"OpenGraph with {len(graph.data)} properties")
        score = max(score, 0.55)
    return _signal(score, evidence, "No JSON-LD, microdata, OpenGraph or embedded JSON")


def _scripts(doc: PageDocument) -> _Scripts:
    out = _Scripts()
    for node in doc.fast.css("script")[:500]:
        kind = (node.attributes.get("type") or "").lower()
        if "json" in kind or "template" in kind:
            continue
        out.count += 1
        if not node.attributes.get("src"):
            out.inline_bytes += len(node.text(deep=True) or "")
    return out


def _technologies(doc: PageDocument, result: FetchResult | None) -> list[str]:
    source = doc.html if len(doc.html) <= 600_000 else doc.html[:300_000] + doc.html[-300_000:]
    found = [name for name, pattern in _TECH_PATTERNS if pattern.search(source)]
    headers = result.headers if result else doc.headers
    powered = clean(headers.get("x-powered-by"), 60)
    server = clean(headers.get("server"), 60)
    for name in ("Express", "PHP", "ASP.NET", "Next.js"):
        if name.lower() in powered.lower():
            found.append(name)
    for name in ("Cloudflare", "nginx", "Apache", "Vercel", "Netlify"):
        if name.lower() in server.lower():
            found.append(name)
    generator = doc.fast.css_first('meta[name="generator"]')
    if generator and (value := clean(generator.attributes.get("content"), 60)):
        name = re.split(r"\s+v?\d|\s*\(", value)[0].strip(" ;,.")
        if name and not any(name.lower() in known.lower() for known in found):
            found.append(name)
    return unique(found)


def _header_endpoints(result: FetchResult | None) -> list[str]:
    """WordPress and well-documented APIs announce themselves in the Link header."""
    out = []
    for match in re.finditer(
        r"<([^>]{1,500})>\s*;\s*rel=\"?([^\";,]{1,80})",
        (result.headers.get("link", "") if result else "")[:4000],
    ):
        if match[2] in ("https://api.w.org/", "service-desc", "api"):
            out.append(absolute_url(match[1], result.final_url if result else "") or "")
    return out


def _short(url: str) -> str:
    parts = urlsplit(url)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def _robots_info(robots: RobotsRules | None, url: str) -> dict[str, Any]:
    if robots is None:
        return {"found": False, "crawl_delay": None, "start_url_allowed": True, "sitemaps": []}
    return {
        "found": robots.found,
        "crawl_delay": robots.crawl_delay,
        "start_url_allowed": robots.allowed(url) if url else True,
        "sitemaps": list(robots.sitemaps)[:50],
    }


def _warn(
    profile: SiteProfile,
    analysis: PageAnalysis | None,
    robots: RobotsRules | None,
    result: FetchResult | None,
) -> None:
    warnings = profile.warnings
    if robots is not None and robots.crawl_delay:
        warnings.append(f"robots.txt asks for {robots.crawl_delay:g} seconds between requests")
    if not profile.robots.get("start_url_allowed", True):
        warnings.append("robots.txt disallows the start address")
    if result and result.url and _domain(result.url) != _domain(result.final_url):
        warnings.append(
            f"The address redirects to another site, {_domain(result.final_url)}. Add it to the allowed domains if you want it crawled."
        )
    if analysis:
        directives = f"{analysis.metadata.get('robots', '')} {(result.headers.get('x-robots-tag', '') if result else '')}".lower()
        if "nofollow" in directives or "none" in directives.split():
            warnings.append("The page asks crawlers not to follow its links")
        if "noai" in directives:
            warnings.append("The page asks that its content is not used for AI")
    if not profile.sitemap_urls and analysis and not analysis.restriction:
        warnings.append("No sitemap found, so pages are discovered through links")


_REASONS = {
    ErrorClass.CAPTCHA: "The site checks that visitors are people here",
    ErrorClass.AUTH_REQUIRED: "The page only shows a sign-in form",
    ErrorClass.PAYWALL: "The content is for subscribers",
}


def _failure(
    profile: SiteProfile, analysis: PageAnalysis | None, result: FetchResult | None, error: FetchError | None
) -> dict[str, str] | None:
    if error is not None:
        return {
            "error_class": str(error.error_class),
            "reason": clean(error.message, 500),
            "suggestion": advice_for(error.error_class),
        }
    if analysis and analysis.restriction:
        return {
            "error_class": str(analysis.restriction),
            "reason": _REASONS.get(analysis.restriction, "Access is restricted"),
            "suggestion": advice_for(analysis.restriction),
        }
    if result and not analysis and not any(signal.detected for signal in profile.traits.values()):
        kind = result.content_type or "an unknown type"
        return {
            "error_class": str(ErrorClass.UNSUPPORTED_CONTENT),
            "reason": f"The address returned {kind}",
            "suggestion": advice_for(ErrorClass.UNSUPPORTED_CONTENT),
        }
    if result is None and analysis is None:
        return {
            "error_class": str(ErrorClass.NO_DATA),
            "reason": "Nothing was fetched",
            "suggestion": advice_for(ErrorClass.CONNECTION),
        }
    return None


def _on(profile: SiteProfile, trait: SiteTrait) -> bool:
    signal = profile.traits.get(trait)
    return bool(signal and signal.detected)


def _strategy(profile: SiteProfile) -> list[str]:
    """Methods in the order they are tried."""
    if profile.failure:
        return []
    steps = []
    page = _on(profile, "static_html") or profile.render_required
    if profile.render_required:
        steps.append("Render pages in a browser, because their content is built by scripts")
    if _on(profile, "api_backed") and any(
        not re.search(r"/(?:feed|rss|atom)", address) for address in profile.api_endpoints
    ):
        steps.append(
            "Read the data endpoints the site itself uses"
            if page
            else "Read the endpoint and follow its pages"
        )
    if _on(profile, "structured_data"):
        steps.append("Read structured data embedded in the pages")
    if page:
        steps.append("Match fields in the page: tables, repeated blocks, then labelled values")
    if _on(profile, "infinite_scroll"):
        steps.append("Scroll to load more items, or follow the endpoint behind the scrolling")
    if _on(profile, "paginated"):
        steps.append("Follow the links to the next pages")
    if profile.sitemap_urls:
        steps.append("Use the sitemap to find pages that are not linked")
    if _on(profile, "documents"):
        steps.append("Extract text and tables from the linked documents")
    return steps


def _bots(profile: SiteProfile, doc: PageDocument | None) -> list[BotType]:
    if profile.failure:
        return []
    bots = [BotType.DISCOVERY]
    if profile.render_required or _on(profile, "infinite_scroll"):
        bots.append(BotType.BROWSER)
    if _on(profile, "api_backed"):
        bots.append(BotType.API)
    if _on(profile, "documents"):
        bots.append(BotType.DOCUMENT)
    if _on(profile, "structured_data"):
        bots.append(BotType.STRUCTURED_DATA)
    if doc is not None and doc.fast.css_first('video, audio, iframe[src*="youtube"], iframe[src*="vimeo"]'):
        bots.append(BotType.MEDIA)
    return [*bots, BotType.VALIDATION]


# --------------------------------------------------------------------------- sitemaps


async def discover_sitemaps(
    url: str, fetcher: SafeFetcher, rules: RobotsRules | None, limit: int
) -> tuple[list[str], list[SitemapEntry]]:
    """Sitemaps named in robots.txt, or at the usual addresses, with index files followed. Stops at `limit` entries."""
    origin = f"{urlsplit(url).scheme}://{urlsplit(url).netloc}"
    listed = [
        address for item in (rules.sitemaps if rules else []) if (address := absolute_url(item, origin + "/"))
    ]
    queue: list[tuple[str, int]] = [(address, 0) for address in unique(listed)[:MAX_SITEMAP_FILES]] or [
        (urljoin(origin, path), 0) for path in _SITEMAP_GUESSES
    ]
    guessed = not listed
    seen: set[str] = {address for address, _ in queue}
    found: list[str] = []
    entries: dict[str, SitemapEntry] = {}
    fetched = 0
    index = 0
    while index < len(queue) and fetched < MAX_SITEMAP_FILES and len(entries) < limit:
        address, depth = queue[index]
        index += 1
        fetched += 1
        try:
            result = await fetcher.fetch(
                address, accept="application/xml,text/xml,text/plain;q=0.8,*/*;q=0.5", retries=1
            )
        except FetchError:
            continue
        children, rows = await asyncio.to_thread(parse_sitemap, result.body, result.final_url, limit)
        if not children and not rows:
            continue
        found.append(address)
        for row in rows:
            if len(entries) >= limit:
                break
            entries.setdefault(row.url, row)
        if depth < 3:
            for child in children:
                if child not in seen and len(queue) < MAX_SITEMAP_FILES * 4:
                    seen.add(child)
                    queue.append((child, depth + 1))
        if guessed and depth == 0:
            queue = [item for item in queue if item[1] > 0 or item[0] == address]  # one guess is enough
            index = queue.index((address, depth)) + 1
    return found, list(entries.values())


def unpack(body: bytes) -> bytes | None:
    """Gunzip with a hard limit on the unpacked size. None when the data is damaged or too large."""
    if body[:2] != b"\x1f\x8b":
        return body if len(body) <= MAX_SITEMAP_BYTES else None
    try:
        stream = zlib.decompressobj(31)
        data = stream.decompress(body, MAX_SITEMAP_BYTES)
    except zlib.error:
        return None
    return None if stream.unconsumed_tail else data


def parse_sitemap(body: bytes, base: str, limit: int = 50_000) -> tuple[list[str], list[SitemapEntry]]:
    """(child sitemaps, page entries) of a sitemap index, URL set, feed or plain list, gzipped or not. Empty when it is none of these."""
    from defusedxml.ElementTree import fromstring

    data = unpack(body)
    if not data:
        return [], []
    start = data[:500].lstrip(b"\xef\xbb\xbf \t\r\n")
    if start[:1] != b"<":
        lines = data.decode("utf-8", "replace").splitlines()[: limit + 1]
        addresses = [line.strip() for line in lines if line.strip()]
        if addresses and all(re.match(r"https?://\S+$", address) for address in addresses[:20]):
            return [], [
                SitemapEntry(link) for address in addresses[:limit] if (link := absolute_url(address, base))
            ]
        return [], []
    if re.match(rb"(?i)<!doctype html|<html", start):
        return [], []
    try:
        root = fromstring(data)
    except Exception:  # damaged XML and forbidden entities raise several types
        return [], []
    kind = _local(root.tag)
    children: list[str] = []
    rows: list[SitemapEntry] = []
    if kind == "sitemapindex":
        for node in root:
            link = next(
                (absolute_url(child.text, base) for child in node if _local(child.tag) == "loc"), None
            )
            if link:
                children.append(link)
    elif kind == "urlset":
        for node in root:
            fields = {_local(child.tag): clean(child.text, 2048) for child in node}
            link = absolute_url(fields.get("loc"), base)
            if link:
                rows.append(
                    SitemapEntry(
                        link,
                        _iso(fields.get("lastmod")),
                        fields.get("changefreq") or None,
                        _priority(fields.get("priority")),
                    )
                )
            if len(rows) >= limit:
                break
    elif kind in ("rss", "feed", "RDF"):
        for node in root.iter():
            if _local(node.tag) in ("item", "entry"):
                fields = {_local(child.tag): clean(child.text or child.get("href"), 2048) for child in node}
                link = absolute_url(fields.get("link"), base)
                if link:
                    rows.append(SitemapEntry(link, _iso(fields.get("pubDate") or fields.get("updated"))))
                if len(rows) >= limit:
                    break
    return unique(children)[:1000], rows


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _iso(value: str | None) -> str | None:
    found = values.find_date(value) if value else None
    return found.iso if found else None


def _priority(value: str | None) -> float | None:
    try:
        number = float(value or "")
    except ValueError:
        return None
    return number if 0 <= number <= 1 else None
