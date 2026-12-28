"""The website that the test suite crawls: a small, fictional business site that covers every case the platform handles.

Start it by hand with `python -m testsite --port 9000` in backend/tests. docs/CONTRACTS.md has the list of paths. Besides those:

    GET /_stats          {"total": 12, "hits": {"/jobs": 3}, "timestamps": {"/jobs": [81.2, 81.9, 83.0]},
                          "max_concurrency": 4, "requests": [{"path", "query", "method", "status", "at", "seconds", "user_agent"}]}
                         Timestamps are time.monotonic() seconds at arrival. /_stats, /_reset and /_edit are not counted.
    GET or POST /_reset  clears the statistics, the /flaky and /ratelimited counters and every edit
    GET /_edit?path=/jobs/3   changes that page by one line, to test recrawls of changed content

HTML pages, documents and media send an ETag and answer If-None-Match with 304.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from math import ceil

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from testsite import pages
from testsite.content import LISTINGS, LISTINGS_PER_PAGE, NOTICES, NOTICES_PER_PAGE, ORDERS
from testsite.files import DOCUMENTS, MEDIA, document, media
from testsite.layout import CSS

DEMO_TOKEN = "demo-token"  # noqa: S105 - published on purpose, it guards invented orders
MAX_SLOW_MS = 30_000


class Stats:
    """What the site has seen since the last reset."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.hits: Counter[str] = Counter()
        self.timestamps: defaultdict[str, list[float]] = defaultdict(list)
        self.requests: deque[dict] = deque(maxlen=5000)
        self.active = 0
        self.max_concurrency = 0
        self.flaky: Counter[str] = Counter()
        self.limited = 0
        self.edits: Counter[str] = Counter()


stats = Stats()


class CountRequests:
    """Records every request, including ones that fail, from arrival until the response is complete."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].startswith("/_"):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        arrived = time.monotonic()
        headers = dict(scope["headers"])
        entry = {
            "path": path,
            "query": scope["query_string"].decode("latin-1"),
            "method": scope["method"],
            "status": None,
            "at": arrived,
            "seconds": None,
            "user_agent": headers.get(b"user-agent", b"").decode("latin-1"),
        }
        stats.hits[path] += 1
        stats.timestamps[path].append(arrived)
        stats.requests.append(entry)
        stats.active += 1
        stats.max_concurrency = max(stats.max_concurrency, stats.active)

        async def watch(message: Message) -> None:
            if message["type"] == "http.response.start":
                entry["status"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, watch)
        finally:
            stats.active = max(0, stats.active - 1)
            entry["seconds"] = round(time.monotonic() - arrived, 4)


# --------------------------------------------------------------------------- responses


def _base(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def _cached(
    request: Request, body: bytes, media_type: str, *, compress: bool = False, status: int = 200
) -> Response:
    """A response with an ETag. Answers conditional requests, and compresses text when the client accepts it."""
    etag = f'"{hashlib.sha256(body).hexdigest()[:20]}"'
    headers = {"ETag": etag, "Cache-Control": "public, max-age=60"}
    if status == 200 and etag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    if compress and "gzip" in request.headers.get("accept-encoding", ""):
        body = gzip.compress(body, 6, mtime=0)
        headers |= {"Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
    return Response(body, status, headers=headers, media_type=media_type)


def _html(request: Request, html: str | None, *, status: int = 200) -> Response:
    if html is None:
        html, status = (
            pages.simple(
                _base(request),
                request.url.path,
                "Page not found",
                "There is nothing at this address. It may have been moved or taken down.",
            ),
            404,
        )
    return _cached(request, html.encode(), "text/html", compress=True, status=status)


def _note(request: Request) -> str:
    count = stats.edits[request.url.path]
    return f'<p class="revision">Updated today, revision {count}.</p>\n' if count else ""


def _bytes(request: Request, body: bytes, media_type: str) -> Response:
    """A file, or part of it when the client sends `Range: bytes=0-1023`."""
    wanted = request.headers.get("range", "")
    if wanted.startswith("bytes=") and "," not in wanted:
        first, _, last = wanted[6:].partition("-")
        try:
            start = int(first) if first else max(0, len(body) - int(last))
            end = min(int(last), len(body) - 1) if first and last else len(body) - 1
        except ValueError:
            start, end = 0, -1
        if start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{len(body)}"})
        headers = {"Content-Range": f"bytes {start}-{end}/{len(body)}", "Accept-Ranges": "bytes"}
        return Response(body[start : end + 1], 206, headers=headers, media_type=media_type)
    response = _cached(request, body, media_type)
    response.headers["Accept-Ranges"] = "bytes"
    return response


def _number(value: str | None, default: int) -> int:
    try:
        return int(value) if value else default
    except ValueError:
        return -1


# --------------------------------------------------------------------------- pages


def _page(render: Callable[..., str]) -> Callable:
    """A page without parameters."""

    async def view(request: Request) -> Response:
        return _html(request, render(_base(request), note=_note(request)))

    return view


async def _refuse(request: Request) -> Response:
    return Response("Forbidden", 403)


def _plain(render: Callable[[str], str]) -> Callable:
    """A page that cannot be edited: app shells and restricted pages."""

    async def view(request: Request) -> Response:
        return _html(request, render(_base(request)))

    return view


async def home(request: Request) -> Response:
    return _html(request, pages.home(_base(request), request.query_params.get("lang", "en"), _note(request)))


async def coins(request: Request) -> Response:
    """Supplies beyond 64 bits, as whole numbers and as floats, the way coin APIs send them."""
    items = [
        {"id": "pepe", "symbol": "pepe", "price": 0.0000042, "total_supply": 420690000000000000000000},
        {"id": "wei", "symbol": "wei", "price": 1.5, "total_supply": 1.2345e27},
        {"id": "bit", "symbol": "bit", "price": 87000, "total_supply": 21000000},
    ]
    return JSONResponse(items)


async def data_page(request: Request) -> Response:
    """Links to a data file, and to a page about a file with such a name."""
    return HTMLResponse(
        '<!doctype html><title>Open data</title><h1>Open data</h1><p><a href="/data/stations.json">Stations</a> '
        '<a href="/data/package.json">package.json</a></p>'
    )


async def data_file(request: Request) -> Response:
    if request.path_params["name"] == "stations.json":
        return JSONResponse([{"name": f"Station {n}", "platforms": n} for n in range(1, 6)])
    return HTMLResponse(
        "<!doctype html><html><title>package.json</title><h1>package.json</h1><p>The file of a project.</p></html>"
    )


async def jobs(request: Request) -> Response:
    return _html(
        request, pages.jobs(_base(request), _number(request.query_params.get("page"), 1), _note(request))
    )


async def job(request: Request) -> Response:
    return _html(request, pages.job(_base(request), request.path_params["number"], _note(request)))


async def product(request: Request) -> Response:
    return _html(request, pages.product(_base(request), request.path_params["number"], _note(request)))


async def article(request: Request) -> Response:
    return _html(request, pages.article(_base(request), request.path_params["slug"], _note(request)))


async def secret(request: Request) -> Response:
    return _html(
        request,
        pages.simple(
            _base(request),
            "/private/secret",
            "Committee papers",
            "robots.txt disallows this page, so a polite crawler never reads this sentence.",
        ),
    )


async def docs_index(request: Request) -> Response:
    # The first visit builds every document, which takes long enough to keep off the event loop.
    return _html(request, await asyncio.to_thread(pages.docs_index, _base(request), _note(request)))


async def docs_redirect(request: Request) -> Response:
    return Response(status_code=308, headers={"Location": "/docs/"})


async def docs_file(request: Request) -> Response:
    name = request.path_params["name"]
    if name not in DOCUMENTS:
        return _html(request, None)
    media_type, body = await asyncio.to_thread(document, name)
    return _bytes(request, body, media_type)


async def media_file(request: Request) -> Response:
    name = request.path_params["name"]
    if name not in MEDIA:
        return _html(request, None)
    media_type, body = await asyncio.to_thread(media, name)
    return _bytes(request, body, media_type)


async def stylesheet(request: Request) -> Response:
    return _cached(request, CSS.encode(), "text/css", compress=True)


# --------------------------------------------------------------------------- robots, sitemaps, feeds and APIs


async def robots(request: Request) -> Response:
    return Response(
        f"User-agent: *\nDisallow: /private/\n\nSitemap: {_base(request)}/sitemap.xml\n",
        media_type="text/plain",
    )


def _xml(render: Callable[[str], str], media_type: str = "application/xml") -> Callable:
    async def view(request: Request) -> Response:
        return _cached(request, render(_base(request)).encode(), media_type, compress=True)

    return view


async def sitemap_items(request: Request) -> Response:
    return Response(
        gzip.compress(pages.sitemap_items(_base(request)).encode(), mtime=0), media_type="application/gzip"
    )


async def openapi(request: Request) -> Response:
    return _cached(request, pages.openapi(_base(request)).encode(), "application/json")


async def listings(request: Request) -> Response:
    page = _number(request.query_params.get("page"), 1)
    if page < 1:
        return JSONResponse({"error": "page must be a number from 1"}, 400)
    first = (page - 1) * LISTINGS_PER_PAGE
    return JSONResponse(
        {
            "page": page,
            "per_page": LISTINGS_PER_PAGE,
            "total": len(LISTINGS),
            "total_pages": ceil(len(LISTINGS) / LISTINGS_PER_PAGE),
            "results": [item.as_json() for item in LISTINGS[first : first + LISTINGS_PER_PAGE]],
        }
    )


async def feed(request: Request) -> Response:
    cursor = request.query_params.get("cursor", "")
    try:
        offset = int(base64.urlsafe_b64decode(cursor).decode().removeprefix("after:")) if cursor else 0
    except ValueError:
        return JSONResponse({"error": "unknown cursor"}, 400)
    end = offset + NOTICES_PER_PAGE
    more = end < len(NOTICES)
    return JSONResponse(
        {
            "items": NOTICES[offset:end],
            "has_more": more,
            "next_cursor": base64.urlsafe_b64encode(f"after:{end:04d}".encode()).decode() if more else None,
        }
    )


async def orders(request: Request) -> Response:
    if request.headers.get("authorization") != f"Bearer {DEMO_TOKEN}":
        return JSONResponse(
            {"error": "A valid bearer token is required"},
            401,
            headers={"WWW-Authenticate": 'Bearer realm="orders"'},
        )
    return JSONResponse({"count": len(ORDERS), "orders": ORDERS})


# --------------------------------------------------------------------------- trouble on purpose


async def flaky(request: Request) -> Response:
    key = request.query_params.get("key", "default")
    failures = _number(request.query_params.get("fail"), 2)
    stats.flaky[key] += 1
    if stats.flaky[key] <= failures:
        return _html(
            request,
            pages.simple(
                _base(request),
                "/flaky",
                "Service unavailable",
                "The weather station is restarting. Try again in a moment.",
            ),
            status=503,
        )
    return _html(
        request,
        pages.simple(
            _base(request),
            "/flaky",
            "Weather station",
            f"It answered after {failures} failures. Wind north-west, force four.",
        ),
    )


async def slow(request: Request) -> Response:
    wait = min(max(_number(request.query_params.get("ms"), 500), 0), MAX_SLOW_MS)
    await asyncio.sleep(wait / 1000)
    return _html(
        request,
        pages.simple(_base(request), "/slow", "Archive search", f"This page took {wait} milliseconds."),
    )


async def status(request: Request) -> Response:
    code = request.path_params["code"]
    if not 200 <= code <= 599:
        return JSONResponse({"error": "use a code from 200 to 599"}, 400)
    if code in (204, 205, 304):
        return Response(status_code=code)
    return _html(
        request,
        pages.simple(
            _base(request),
            f"/status/{code}",
            f"Status {code}",
            f"This page always answers with status {code}.",
        ),
        status=code,
    )


async def ratelimited(request: Request) -> Response:
    """429 for the first, third, fifth request and so on. A client that waits and retries gets through."""
    stats.limited += 1
    if stats.limited % 2:
        return JSONResponse({"error": "Too many requests"}, 429, headers={"Retry-After": "1"})
    return _html(
        request,
        pages.simple(
            _base(request), "/ratelimited", "Webcam", "The camera shows fog. Thank you for waiting."
        ),
    )


async def redirect(request: Request) -> Response:
    # An open redirect on purpose: crawlers have to check where every hop leads.
    target = request.query_params.get("to", "/")
    return Response(
        status_code=302,
        headers={
            "Location": target.encode("latin-1", "ignore")
            .decode("latin-1")
            .replace("\r", "")
            .replace("\n", "")
        },
    )


# --------------------------------------------------------------------------- test controls


async def show_stats(request: Request) -> Response:
    return JSONResponse(
        {
            "total": stats.hits.total(),
            "hits": dict(stats.hits),
            "timestamps": dict(stats.timestamps),
            "max_concurrency": stats.max_concurrency,
            "active": stats.active,
            "now": time.monotonic(),
            "requests": list(stats.requests),
        }
    )


async def reset(request: Request) -> Response:
    active = stats.active
    stats.reset()
    stats.active = active
    return JSONResponse({"ok": True})


async def edit(request: Request) -> Response:
    path = request.query_params.get("path", "")
    stats.edits[path] += 1
    return JSONResponse({"ok": True, "path": path, "revision": stats.edits[path]})


async def health(request: Request) -> Response:
    return JSONResponse({"status": "ok"})


async def not_found(request: Request, exc: Exception) -> Response:
    return _html(request, None)


app = Starlette(
    routes=[
        Route("/", home),
        Route("/jobs", jobs),
        Route("/jobs/{number:int}", job),
        Route("/products", _page(pages.products)),
        Route("/products/{number:int}", product),
        Route("/blog", _page(pages.blog)),
        Route("/blog/{slug}", article),
        Route("/tables", _page(pages.tables)),
        Route("/spa", _plain(pages.spa)),
        Route("/infinite", _plain(pages.infinite)),
        Route("/docs", docs_redirect),
        Route("/docs/", docs_index),
        Route("/docs/{name}", docs_file),
        Route("/gallery", _page(pages.gallery)),
        Route("/media/{name}", media_file),
        Route("/static/site.css", stylesheet),
        Route("/private/secret", secret),
        Route("/robots.txt", robots),
        Route("/sitemap.xml", _xml(pages.sitemap_index)),
        Route("/sitemap-pages.xml", _xml(pages.sitemap_pages)),
        Route("/sitemap-items.xml.gz", sitemap_items),
        Route("/feed.xml", _xml(pages.feed_xml, "application/rss+xml")),
        Route("/openapi.json", openapi),
        Route("/api/v1/listings", listings),
        Route("/api/v1/feed", feed),
        Route("/api/v1/coins", coins),
        Route("/data", data_page),
        Route("/data/{name}", data_file),
        Route("/api/v1/catalog.xml", _xml(pages.catalog_xml)),
        Route("/api/secure/orders", orders),
        Route("/flaky", flaky),
        Route("/slow", slow),
        Route("/status/{code:int}", status),
        Route("/ratelimited", ratelimited),
        Route("/redirect", redirect),
        Route("/captcha", _plain(pages.captcha)),
        Route("/fortress", _plain(pages.fortress)),
        Route("/fortress/{n:int}", _plain(pages.fortress_page)),
        Route("/refusing", _plain(pages.refusing)),
        Route("/refusing/{n:int}", _refuse),
        Route("/login-wall", _plain(pages.login_wall), methods=["GET", "POST"]),
        Route("/paywall", _plain(pages.paywall)),
        Route("/_stats", show_stats),
        Route("/_reset", reset, methods=["GET", "POST"]),
        Route("/_edit", edit, methods=["GET", "POST"]),
        Route("/_health", health),
    ],
    exception_handlers={404: not_found},
)
app.add_middleware(CountRequests)
