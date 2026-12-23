"""Chromium through Playwright, behind the guard proxy.

Chromium resolves names, follows redirects and loads subresources by itself, so checking URLs from the outside is not enough. All of
its traffic goes through GuardProxy instead, which applies the same address rules as SafeFetcher to every connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from playwright.async_api import (
    Browser,
    Error,
    Page,
    Playwright,
    Request,
    Response,
    Route,
    TimeoutError,
    async_playwright,
)

from omniscrape.config import Settings
from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError
from omniscrape.net.guard_proxy import GuardProxy
from omniscrape.net.ssrf import SsrfGuard

SKIPPED_RESOURCES = {"image", "media", "font", "texttrack", "eventsource", "manifest"}
LOAD_MORE = re.compile(r"^\s*(load|show|view|see)\s+more\b.{0,20}$", re.I)
MAX_API_CALLS = 40
MAX_HTML_CHARS = 10_000_000

# Text length and node count, to tell when a page has stopped growing.
SIZE_SCRIPT = "() => [document.body ? document.body.innerText.length : 0, document.getElementsByTagName('*').length, document.documentElement.scrollHeight]"
# Serialize open shadow roots too, where the browser supports it. Otherwise their content would be missing.
HTML_SCRIPT = """() => {
  const roots = [];
  const walk = (node) => { for (const el of node.querySelectorAll('*')) if (el.shadowRoot) { roots.push(el.shadowRoot); walk(el.shadowRoot); } };
  walk(document);
  const doc = document.documentElement;
  const html = roots.length && doc.getHTML ? '<html>' + doc.getHTML({ shadowRoots: roots }).replaceAll(/<template shadowrootmode="[a-z]+"[^>]*>/g, '<div>').replaceAll('</template>', '</div>') + '</html>' : doc.outerHTML;
  return html;
}"""


@dataclass(slots=True)
class Rendered:
    final_url: str
    status_code: int
    headers: dict[str, str]
    html: str
    elapsed_ms: int
    scrolls: int = 0
    api_calls: list[str] = field(default_factory=list)  # JSON the page loaded by itself
    bytes_received: int = 0


class BrowserSession:
    """One Chromium for one bot. Each page gets a fresh context, so sites can't see each other's cookies."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.guard = SsrfGuard(settings.ssrf_allow_hosts, settings.allowed_ports)
        self.proxy = GuardProxy(self.guard)
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._launching = asyncio.Lock()

    async def start(self) -> None:
        self._proxy_url = await self.proxy.start()
        self._playwright = await async_playwright().start()
        await self._launch()

    async def _launch(self) -> Browser:
        assert self._playwright is not None
        async with self._launching:
            if self._browser is None or not self._browser.is_connected():
                self._browser = await self._playwright.chromium.launch(
                    executable_path=self.settings.browser_executable,
                    chromium_sandbox=self.settings.browser_sandbox,
                    proxy={
                        "server": self._proxy_url,
                        "bypass": "<-loopback>",
                    },  # loopback goes through the proxy as well
                    args=[
                        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                        "--disable-quic",
                        "--dns-prefetch-disable",
                        "--disable-background-networking",
                        "--disable-dev-shm-usage",
                        "--disable-features=Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider",
                    ],
                )
            return self._browser

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            if self._browser:
                await self._browser.close()
        with contextlib.suppress(Exception):
            if self._playwright:
                await self._playwright.stop()
        await self.proxy.stop()

    async def render(
        self, url: str, *, timeout: float, max_scrolls: int, stop: asyncio.Event | None = None
    ) -> Rendered:
        """Open a page, let it settle, scroll through it, and return what a visitor would have in front of them."""
        self.guard.check_url(url)
        started = time.monotonic()
        before = self.proxy.bytes_received
        browser = await self._launch()
        try:
            context = await browser.new_context(
                user_agent=self.settings.user_agent,
                viewport={"width": 1366, "height": 900},
                service_workers="block",
                accept_downloads=False,
                java_script_enabled=True,
                locale="en-US",
            )
        except Error as exc:
            raise FetchError(
                f"The browser is not available: {_short(exc)}", ErrorClass.BROWSER_ERROR, url=url
            ) from exc
        try:
            context.set_default_timeout(timeout * 1000)
            page = await context.new_page()
            api_calls: list[str] = []
            await page.route("**/*", self._route)
            page.on("response", lambda response: self._note_api(response, url, api_calls))
            page.on("dialog", lambda dialog: asyncio.ensure_future(_dismiss(dialog)))
            page.on("popup", lambda popup: asyncio.ensure_future(popup.close()))
            response = await self._open(page, url, timeout)
            await self._settle(page, limit=min(8.0, timeout / 2))
            scrolls = await self._scroll(page, max_scrolls, deadline=started + timeout * 3, stop=stop)
            html = await page.evaluate(HTML_SCRIPT)
            if len(html) > MAX_HTML_CHARS:
                raise FetchError("The rendered page is too large", ErrorClass.TOO_LARGE, url=url)
            return Rendered(
                final_url=page.url,
                status_code=response.status if response else 200,
                headers={k.lower(): v for k, v in (response.headers if response else {}).items()},
                html=html,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                scrolls=scrolls,
                api_calls=api_calls,
                bytes_received=self.proxy.bytes_received - before,
            )
        except TimeoutError as exc:
            raise FetchError(
                f"The page did not load within {timeout:.0f} s", ErrorClass.TIMEOUT, url=url
            ) from exc
        except Error as exc:
            raise self._classify(exc, url) from exc
        finally:
            with contextlib.suppress(Exception):
                await context.close()

    # ---- steps

    async def _open(self, page: Page, url: str, timeout: float) -> Response | None:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
        status = response.status if response else 200
        if status >= 400:
            kinds = {
                401: ErrorClass.AUTH_REQUIRED,
                404: ErrorClass.NOT_FOUND,
                410: ErrorClass.NOT_FOUND,
                403: ErrorClass.REFUSED,
                451: ErrorClass.REFUSED,
                429: ErrorClass.RATE_LIMITED,
            }
            host = urlsplit(page.url).hostname or ""  # after redirects
            blocked = status == 403 and any(host in entry for entry in self.proxy.blocked)
            if blocked:
                raise FetchError(
                    "The page led to a private or reserved address",
                    ErrorClass.SSRF_BLOCKED,
                    status_code=status,
                    url=url,
                )
            kind = kinds.get(status, ErrorClass.SERVER_ERROR if status >= 500 else ErrorClass.CLIENT_ERROR)
            raise FetchError(f"The server answered {status}", kind, status_code=status, url=url)
        return response

    @staticmethod
    async def _settle(page: Page, limit: float) -> None:
        """Wait until the network is quiet and the page has stopped growing, but not forever."""
        deadline = time.monotonic() + limit
        with contextlib.suppress(TimeoutError):
            await page.wait_for_load_state("networkidle", timeout=limit * 1000)
        last = None
        while time.monotonic() < deadline:
            size = await page.evaluate(SIZE_SCRIPT)
            if size == last:
                return
            last = size
            await page.wait_for_timeout(200)

    async def _scroll(
        self, page: Page, max_scrolls: int, *, deadline: float, stop: asyncio.Event | None
    ) -> int:
        """Scroll down, and press "load more" buttons, for as long as new content keeps appearing."""
        scrolls = still = 0
        size = await page.evaluate(SIZE_SCRIPT)
        while (
            scrolls < max_scrolls
            and still < 2
            and time.monotonic() < deadline
            and not (stop and stop.is_set())
        ):
            await page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
            await self._press_load_more(page)
            for _ in range(8):  # up to 1.6 s for the next batch
                await page.wait_for_timeout(200)
                now = await page.evaluate(SIZE_SCRIPT)
                if now != size:
                    break
            with contextlib.suppress(TimeoutError):
                await page.wait_for_load_state("networkidle", timeout=1500)
            now = await page.evaluate(SIZE_SCRIPT)
            grew = now[0] > size[0] or now[1] > size[1]
            still = 0 if grew else still + 1
            scrolls += 1 if grew else 0
            size = now
        return scrolls

    @staticmethod
    async def _press_load_more(page: Page) -> None:
        """Only real buttons outside forms. Links would leave the page, and forms could send something."""
        buttons = page.get_by_role("button", name=LOAD_MORE)
        with contextlib.suppress(Error, TimeoutError):
            if await buttons.count():
                button = buttons.first
                if (
                    await button.is_visible()
                    and await button.is_enabled()
                    and not await button.evaluate("el => !!el.closest('form') || el.tagName === 'A'")
                ):
                    await button.click(timeout=1000)

    async def _route(self, route: Route) -> None:
        request = route.request
        with contextlib.suppress(Error):
            if request.resource_type in SKIPPED_RESOURCES or (
                request.method not in ("GET", "HEAD", "POST", "OPTIONS")
            ):
                await route.abort()
            else:
                await route.continue_()

    @staticmethod
    def _note_api(response: Response, page_url: str, calls: list[str]) -> None:
        """Remember JSON that the page fetched with a plain GET. The API bot can read the rest of it page by page."""
        request: Request = response.request
        if (
            request.resource_type not in ("fetch", "xhr")
            or request.method != "GET"
            or not response.ok
            or len(calls) >= MAX_API_CALLS
        ):
            return
        if (
            "json" in response.headers.get("content-type", "")
            and urlsplit(response.url).hostname == urlsplit(page_url).hostname
            and response.url not in calls
        ):
            calls.append(response.url)

    @staticmethod
    def _classify(exc: Error, url: str) -> FetchError:
        text = str(exc)
        table = (
            ("ERR_NAME_NOT_RESOLVED", ErrorClass.DNS, "The domain name did not resolve"),
            ("ERR_TOO_MANY_REDIRECTS", ErrorClass.TOO_MANY_REDIRECTS, "The page redirects in a loop"),
            ("ERR_CERT", ErrorClass.TLS, "The site's certificate could not be verified"),
            ("ERR_SSL", ErrorClass.TLS, "A secure connection could not be made"),
            (
                "ERR_TUNNEL_CONNECTION_FAILED",
                ErrorClass.CONNECTION,
                "The connection was refused or not allowed",
            ),
            ("ERR_CONNECTION", ErrorClass.CONNECTION, "The connection failed"),
            ("ERR_EMPTY_RESPONSE", ErrorClass.CONNECTION, "The server sent nothing back"),
            (
                "Download is starting",
                ErrorClass.UNSUPPORTED_CONTENT,
                "The address starts a download instead of showing a page",
            ),
        )
        for marker, kind, message in table:
            if marker in text:
                return FetchError(message, kind, url=url)
        return FetchError(f"The browser failed: {_short(exc)}", ErrorClass.BROWSER_ERROR, url=url)


async def _dismiss(dialog: object) -> None:
    with contextlib.suppress(Exception):
        await dialog.dismiss()  # type: ignore[attr-defined]


def _short(exc: Exception) -> str:
    return str(exc).splitlines()[0][:200]
