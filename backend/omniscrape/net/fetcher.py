"""The only way the platform fetches anything over HTTP.

One fetch may take several requests: redirects are followed here, not by HTTPX, so that every hop passes the same checks as
the first URL (address, scope, robots.txt, rate limit), and transient failures are retried with backoff.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import math
import random
import re
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
from typing import Any, Self
from urllib.parse import urljoin

import httpcore
import httpx

from omniscrape.config import Settings
from omniscrape.contracts import AuthSpec, FetchResult, RetryCallback
from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError, SsrfError
from omniscrape.net.decoding import ACCEPT_ENCODING, PIECE, decoder_for, detect_charset
from omniscrape.net.ratelimit import DomainLimiter
from omniscrape.net.robots import MAX_ROBOTS_BYTES, RobotsCache, RobotsRules
from omniscrape.net.ssrf import SsrfGuard, UnknownHostError
from omniscrape.net.transport import PinnedTransport
from omniscrape.net.urls import (
    host_of,
    is_public_suffix,
    is_same_or_subdomain,
    normalize_url,
    registrable_domain,
    resolve_url,
)

log = logging.getLogger(__name__)

DEFAULT_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
REDIRECTS = frozenset({301, 302, 303, 307, 308})
ROBOTS_REDIRECTS = 5  # RFC 9309, section 2.3.1.2
# A body may take longer than the timeout as long as it arrives at least this fast.
MIN_BYTES_PER_SECOND = 32 * 1024
# Error and redirect bodies up to this size are read and thrown away, so the connection can be used again.
DRAIN_BYTES = 64 * 1024

# Set by this module, or they would change who we are, where the request goes or how it is framed.
# fmt: off
_RESERVED_HEADERS = frozenset({
    "host", "user-agent", "connection", "content-length", "transfer-encoding", "te", "trailer", "upgrade",
    "keep-alive", "range", "accept-encoding", "if-none-match", "if-modified-since", "proxy-authorization",
    "proxy-connection",
})
# fmt: on
# Caller headers that say nothing about the caller's rights. All others stay behind when a redirect leaves the site.
_NEUTRAL_HEADERS = frozenset({"accept", "accept-language", "cache-control", "pragma", "x-requested-with"})


# Everything a request can fail with. Anything else is a bug and passes through.
_FAILURES = (
    FetchError,
    httpcore.TimeoutException,
    httpcore.NetworkError,
    httpcore.ProtocolError,
    httpx.InvalidURL,
    UnicodeError,
    OSError,
)


@dataclass(slots=True)
class _Job:
    """What stays the same over all hops and retries of one fetch."""

    accept: str = DEFAULT_ACCEPT
    headers: dict[str, str] = field(default_factory=dict)
    etag: str | None = None
    last_modified: str | None = None
    limit: int = 0
    keep: int | None = None  # stop after this many bytes, which is not an error
    use_range: bool = False
    robots: bool = True
    scope: bool = True
    authenticate: bool = True
    max_redirects: int = 0
    retries_left: int = 0
    retries_used: int = 0


@dataclass(slots=True)
class _Redirect:
    location: str
    status_code: int
    elapsed: float


class _BoundedCookies(CookieJar):
    """Cookies live as long as the fetcher and follow the usual domain rules. A site can't fill the memory with them."""

    LIMIT = 300

    def __init__(self) -> None:
        super().__init__(DefaultCookiePolicy(strict_domain=True))

    def set_cookie(self, cookie: Cookie) -> None:
        if len(cookie.value or "") > 4096:
            return
        if len(self) >= self.LIMIT:
            self.clear()
        super().set_cookie(cookie)


class SafeFetcher:
    """Fetches URLs within the limits of the settings. One per bot process, closed with `aclose` or `async with`."""

    backoff_base = 0.5
    # The longest pause between two tries. When a site asks for more, the caller gets the error and its retry_after.
    max_wait = 30.0

    def __init__(
        self,
        settings: Settings,
        *,
        redis: Any = None,
        guard: SsrfGuard | None = None,
        scope: Callable[[str], bool] | None = None,
        auth: AuthSpec | None = None,
        crawl_delay: float | None = None,
        max_concurrency: int | None = None,
        timeout: float | None = None,
        on_retry: RetryCallback | None = None,
    ):
        self._settings = settings
        self._guard = guard or SsrfGuard(settings.ssrf_allow_hosts, settings.allowed_ports)
        self._scope = scope
        self._auth = auth
        self._auth_domain = _credential_domain(auth.domain) if auth else ""
        self._delay = max(crawl_delay or 0.0, settings.min_crawl_delay_seconds)
        self._concurrency = min(
            max_concurrency or settings.max_domain_concurrency, settings.max_domain_concurrency
        )
        self._timeout = timeout or settings.request_timeout_seconds
        self._on_retry = on_retry
        self._limiter = DomainLimiter(
            redis, min_delay=settings.min_crawl_delay_seconds, max_concurrency=settings.max_domain_concurrency
        )
        self._robots = RobotsCache(self._load_robots, user_agent=settings.user_agent, redis=redis)
        self._robots_override = [_credential_domain(domain) for domain in settings.robots_override_domains]
        self._api_hosts = {host.lower() for host in settings.documented_api_hosts}
        self._client = httpx.AsyncClient(
            transport=PinnedTransport(self._guard),
            trust_env=False,
            follow_redirects=False,
            timeout=self._timeout,
            cookies=_BoundedCookies(),
            headers={"User-Agent": settings.user_agent, "Accept-Encoding": ACCEPT_ENCODING},
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()
        await self._limiter.aclose()

    async def fetch(
        self,
        url: str,
        *,
        accept: str | None = None,
        headers: dict[str, str] | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        max_bytes: int | None = None,
        first_bytes: int | None = None,
        respect_robots: bool = True,
        check_scope: bool = True,
        retries: int | None = None,
    ) -> FetchResult:
        """GET a URL. Raises FetchError with an ErrorClass for everything but 2xx and 304.

        `max_bytes` limits the decompressed body and defaults to the page limit. `first_bytes` asks for the start of a file
        and stops reading there even when the server sends all of it. The result's `redirects` lists the URLs that answered
        with a redirect, and `attempts` counts retries but not redirects. Caller headers can't replace the user agent or
        anything that frames the request, and most of them are dropped when a redirect leaves the site.
        """
        job = _Job(
            accept=accept or DEFAULT_ACCEPT,
            headers={k: v for k, v in (headers or {}).items() if k.lower() not in _RESERVED_HEADERS},
            etag=etag,
            last_modified=last_modified,
            limit=self._settings.max_page_bytes if max_bytes is None else max_bytes,
            keep=first_bytes,
            use_range=first_bytes is not None,
            robots=respect_robots,
            scope=check_scope,
            max_redirects=self._settings.max_redirects,
            retries_left=self._settings.max_retries if retries is None else retries,
        )
        return await self._run(self._usable(url), job)

    async def robots_for(self, url: str) -> RobotsRules:
        """Rules for the site of this URL. A site that can't be reached disallows everything and says why in `.error`."""
        url = self._usable(url)
        self._guard.check_url(url)
        rules = await self._robots.get(url)
        return rules.overridden() if self._robots_exempt(url) else rules

    # ----------------------------------------------------------------------- one fetch, many requests

    async def _run(self, url: str, job: _Job) -> FetchResult:
        current = url
        visited: list[str] = []
        elapsed = 0.0
        trusted = True  # may this hop see the caller's headers and credential?
        while True:
            delay = await self._admit(current, job)
            answer = await self._send(
                current, self._headers(current, job, trusted=trusted), delay, job, trusted
            )
            if isinstance(answer, FetchResult):
                answer.url = url
                answer.redirects = visited
                answer.attempts = job.retries_used + 1
                answer.elapsed_ms += round(elapsed * 1000)
                return answer
            elapsed += answer.elapsed
            visited.append(current)
            if len(visited) > job.max_redirects:
                raise FetchError(
                    f"More than {job.max_redirects} redirects",
                    ErrorClass.TOO_MANY_REDIRECTS,
                    status_code=answer.status_code,
                    url=url,
                )
            target = self.without_key(self._redirect_target(answer.location, current))
            # Once lost, trust doesn't come back: a foreign site must not be able to choose where credentials are used.
            trusted = trusted and self._keeps_trust(url, current, target)
            current = target

    def _usable(self, url: str) -> str:
        normalized = normalize_url(url)
        if normalized is None:
            self._guard.check_url(url)  # more precise about forbidden schemes and embedded passwords
            raise FetchError("Not a usable web address", ErrorClass.CLIENT_ERROR, url=url)
        return normalized

    def _redirect_target(self, location: str, current: str) -> str:
        target = resolve_url(location, current)
        if target is None:
            try:
                self._guard.check_url(urljoin(current, location))
            except ValueError:  # urljoin on something like "http://["
                pass
            raise FetchError(
                "The redirect points to an unusable address", ErrorClass.CLIENT_ERROR, url=current
            )
        return target

    async def _admit(self, url: str, job: _Job) -> float:
        """All checks that need no connection to the page itself. Returns the delay to keep for this site."""
        self._guard.check_url(url)
        if job.scope and self._scope is not None and not self._scope(url):
            raise FetchError("The address is outside this crawl's scope", ErrorClass.OUT_OF_SCOPE, url=url)
        if not job.robots or self._robots_exempt(url):
            return self._delay
        rules = await self._robots.get(url)
        if rules.error is not None:
            # The site is down or forbidden, not closed to robots. Say so. Its own retries are already used up.
            raise _again(rules.error, url)
        if not rules.allowed(url):
            reason = (
                "robots.txt disallows this address"
                if rules.default_allowed
                else f"robots.txt answered {rules.status_code}, so nothing on this site is fetched for now"
            )
            raise FetchError(reason, ErrorClass.ROBOTS_DISALLOWED, url=url)
        return max(self._delay, rules.crawl_delay or 0.0)

    def _robots_exempt(self, url: str) -> bool:
        host = host_of(url)
        return host in self._api_hosts or any(
            is_same_or_subdomain(host, domain) for domain in self._robots_override
        )

    async def _load_robots(self, url: str) -> tuple[int, str]:
        job = _Job(
            accept="text/plain,*/*;q=0.5",
            limit=2 * MAX_ROBOTS_BYTES,
            keep=MAX_ROBOTS_BYTES,
            robots=False,
            scope=False,
            authenticate=False,
            max_redirects=ROBOTS_REDIRECTS,
            retries_left=min(2, self._settings.max_retries),
        )
        try:
            result = await self._run(url, job)
        except FetchError as exc:
            if exc.status_code is None or exc.status_code < 300:  # an unreadable file is not an empty one
                raise
            return exc.status_code, ""
        return result.status_code, result.body.decode("utf-8-sig", errors="replace")

    # ----------------------------------------------------------------------- headers and credentials

    def _headers(self, url: str, job: _Job, *, trusted: bool) -> dict[str, str]:
        headers = {"Accept": job.accept}
        headers.update({k: v for k, v in job.headers.items() if trusted or k.lower() in _NEUTRAL_HEADERS})
        if job.etag and job.etag.isascii():
            headers["If-None-Match"] = job.etag
        if job.last_modified and job.last_modified.isascii():
            headers["If-Modified-Since"] = job.last_modified
        if job.use_range and job.keep:
            headers["Range"] = f"bytes=0-{job.keep - 1}"
            # The start of a compressed file is not the start of the file.
            headers["Accept-Encoding"] = "identity"
        if (
            trusted
            and job.authenticate
            and self._auth is not None
            and self._auth.scheme != "query"
            and self._may_authenticate(url)
        ):
            headers = {k: v for k, v in headers.items() if k.lower() != self._auth.header_name.lower()}
            headers[self._auth.header_name] = _credential_value(self._auth)
        return headers

    def _with_key(self, url: str) -> str:
        if self._auth is None or self._auth.scheme != "query" or not self._may_authenticate(url):
            return url
        return str(httpx.URL(self.without_key(url)).copy_add_param(self._auth.header_name, self._auth.secret))

    def without_key(self, url: str) -> str:
        """Servers like to repeat the query string in redirects and next-page links. Keep the key out of stored addresses."""
        if self._auth is None or self._auth.scheme != "query":
            return url
        parsed = httpx.URL(url)
        name = self._auth.header_name
        return str(parsed.copy_remove_param(name)) if name in parsed.params else url

    def _may_authenticate(self, url: str) -> bool:
        if not is_same_or_subdomain(host_of(url), self._auth_domain):
            return False
        # A plain http link on the site is enough to put the secret on the wire for everyone. Only test hosts may do that.
        target = httpx.URL(url)
        return target.scheme == "https" or self._guard.is_exempt(target.host, target.port or 80)

    def _keeps_trust(self, start: str, current: str, target: str) -> bool:
        if current.startswith("https:") and not target.startswith("https:"):
            return False
        host = host_of(target)
        return is_same_or_subdomain(host, host_of(start)) or is_same_or_subdomain(host, self._auth_domain)

    # ----------------------------------------------------------------------- one request with retries

    async def _send(
        self, url: str, headers: dict[str, str], delay: float, job: _Job, trusted: bool
    ) -> FetchResult | _Redirect:
        domain = registrable_domain(url)
        wire_url = self._with_key(url) if trusted and job.authenticate else url
        while True:
            try:
                async with self._limiter.slot(
                    domain, delay=delay, concurrency=self._concurrency, max_wait=self.max_wait
                ):
                    return await self._request(url, wire_url, headers, job)
            except _FAILURES as exc:
                error = self._classify(exc)
                error.url = url
                if error.retry_after and error.status_code in (429, 503):
                    await self._limiter.cooldown(domain, error.retry_after)
                backoff = min(self.backoff_base * 2**job.retries_used, self.max_wait) * random.uniform(
                    0.5, 1.0
                )
                wait = max(backoff, error.retry_after or 0.0)
                retryable = error.transient and not isinstance(error, UnknownHostError)
                if not retryable or job.retries_left <= 0 or wait > self.max_wait:
                    if error is exc:
                        raise
                    raise error from exc
            job.retries_left -= 1
            job.retries_used += 1
            if self._on_retry is not None:
                self._on_retry(url, job.retries_used, wait, error)
            await asyncio.sleep(wait)

    def _classify(self, exc: Exception) -> FetchError:
        if isinstance(exc, FetchError):
            return exc
        if isinstance(exc, httpcore.TimeoutException | TimeoutError):
            return FetchError(f"No answer within {self._timeout:g} seconds", ErrorClass.TIMEOUT)
        if isinstance(exc, httpcore.LocalProtocolError | httpx.InvalidURL | UnicodeError):
            return FetchError(f"The request is not valid: {exc}", ErrorClass.CLIENT_ERROR)
        return _connection_error(exc)

    async def _request(
        self, url: str, wire_url: str, headers: dict[str, str], job: _Job
    ) -> FetchResult | _Redirect:
        """`wire_url` may carry a key that belongs in no log, record or stored page. Everything else uses `url`."""
        started = time.monotonic()
        async with asyncio.timeout(self._timeout) as deadline:
            async with self._client.stream("GET", wire_url, headers=headers) as response:
                status = response.status_code
                if _is_challenge(response.headers):
                    raise FetchError(
                        "The site checks that visitors are people here",
                        ErrorClass.CAPTCHA,
                        status_code=status,
                        url=url,
                    )
                if status in REDIRECTS or status == 304 or status >= 400:
                    await _drain(response)
                    if status >= 400:
                        raise _status_error(status, response.headers)
                    location = response.headers.get("location")
                    if status != 304 and location:
                        return _Redirect(location, status, time.monotonic() - started)
                if status != 304 and not 200 <= status < 300:
                    raise FetchError(
                        f"The server answered {status} without saying where to go",
                        ErrorClass.CLIENT_ERROR,
                        status_code=status,
                    )
                body, truncated = b"", False
                if status != 304:
                    body, truncated = await self._read(response, job, deadline)
                content_type = response.headers.get("content-type", "")
                return FetchResult(
                    url=url,
                    final_url=url,
                    status_code=status,
                    headers=dict(response.headers.items()),
                    body=body,
                    content_type=content_type.partition(";")[0].strip().lower(),
                    charset=detect_charset(content_type, body),
                    elapsed_ms=round((time.monotonic() - started) * 1000),
                    not_modified=status == 304,
                    truncated=truncated and job.use_range,
                )

    async def _read(
        self, response: httpx.Response, job: _Job, deadline: asyncio.Timeout
    ) -> tuple[bytes, bool]:
        """(body, cut short). Limits count decompressed bytes, and compressed ones too, for streams that inflate to nothing."""
        encoding = response.headers.get("content-encoding", "")
        length = _to_int(response.headers.get("content-length"))
        range_total = _range_total(response.headers.get("content-range"))
        if job.keep is None and length is not None and length > job.limit:
            raise _too_large(job.limit, response.status_code)
        decoder = decoder_for(encoding)
        started = asyncio.get_running_loop().time()
        body = bytearray()
        received = 0
        async for chunk in response.aiter_raw():
            received += len(chunk)
            deadline.reschedule(started + self._timeout + received / MIN_BYTES_PER_SECOND)
            for piece in decoder.feed(chunk):
                body += piece
                if job.keep is not None and len(body) >= job.keep:
                    total = range_total or (None if encoding else length)
                    return bytes(body[: job.keep]), total is None or total > job.keep
                if len(body) > job.limit:
                    raise _too_large(job.limit, response.status_code)
            if received > job.limit + PIECE:
                raise _too_large(job.limit, response.status_code)
        decoder.finish()
        return bytes(body), range_total is not None and range_total > len(body)


# --------------------------------------------------------------------------- helpers


def _credential_domain(domain: str) -> str:
    """Host part of what a person typed as a domain. Empty, so it matches nothing, for a public suffix such as "co.uk"."""
    host = host_of(domain if "://" in domain else f"http://{domain.strip().removeprefix('*.')}")
    return "" if is_public_suffix(host) else host


def _credential_value(auth: AuthSpec) -> str:
    if auth.scheme == "bearer":
        return f"Bearer {auth.secret}"
    if auth.scheme == "basic":
        return "Basic " + base64.b64encode(auth.secret.encode()).decode("ascii")
    return auth.secret


async def _drain(response: httpx.Response) -> None:
    length = _to_int(response.headers.get("content-length"))
    if length is None or length > DRAIN_BYTES:
        return
    try:
        async with asyncio.timeout(1.0):
            async for _ in response.aiter_raw():
                pass
    except (TimeoutError, httpcore.TimeoutException, httpcore.NetworkError, httpcore.ProtocolError):
        pass  # only costs the connection


def _is_challenge(headers: httpx.Headers) -> bool:
    """Bot checks that announce themselves. Never solved, only reported."""
    return headers.get("cf-mitigated", "").lower() == "challenge" or headers.get(
        "x-amzn-waf-action", ""
    ).lower() in ("captcha", "challenge")


def _status_error(status: int, headers: httpx.Headers) -> FetchError:
    if status == 401 or (status == 403 and "www-authenticate" in headers):
        error_class = ErrorClass.AUTH_REQUIRED
    elif status == 402:
        error_class = ErrorClass.PAYWALL
    elif status in (403, 451):
        error_class = ErrorClass.REFUSED
    elif status in (404, 410):
        error_class = ErrorClass.NOT_FOUND
    elif status == 408:
        error_class = ErrorClass.TIMEOUT
    elif status == 429:
        error_class = ErrorClass.RATE_LIMITED
    elif status >= 500:
        error_class = ErrorClass.SERVER_ERROR
    else:
        error_class = ErrorClass.CLIENT_ERROR
    try:
        phrase = f"{status} {HTTPStatus(status).phrase}"
    except ValueError:
        phrase = str(status)
    return FetchError(
        f"The server answered {phrase}",
        error_class,
        status_code=status,
        retry_after=parse_retry_after(headers.get("retry-after")),
    )


def parse_retry_after(value: str | None) -> float | None:
    """Seconds from now, for both the number and the date form. None when missing, unreadable or in the past."""
    if not value:
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,9}(\.[0-9]{1,6})?", value):
        return float(value) or None
    try:
        when = parsedate_to_datetime(value)
        seconds = (when.replace(tzinfo=when.tzinfo or UTC) - datetime.now(UTC)).total_seconds()
    except (ValueError, OverflowError, TypeError):
        return None
    return seconds if seconds > 0 and math.isfinite(seconds) else None


def _connection_error(exc: BaseException) -> FetchError:
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ssl.SSLError) and not isinstance(
            cause, ssl.SSLEOFError | ssl.SSLZeroReturnError | ssl.SSLSyscallError
        ):
            detail = getattr(cause, "verify_message", "") or cause.reason or "handshake failed"
            return FetchError(f"No secure connection: {detail}", ErrorClass.TLS)
        cause = cause.__cause__ or cause.__context__
    return FetchError(f"The connection failed: {exc or type(exc).__name__}", ErrorClass.CONNECTION)


def _again(error: FetchError, url: str) -> FetchError:
    """A fresh exception, because one that is cached and raised repeatedly collects tracebacks."""
    if isinstance(error, SsrfError):
        return SsrfError(error.message, url=url)
    return FetchError(
        error.message,
        error.error_class,
        status_code=error.status_code,
        retry_after=error.retry_after,
        url=url,
    )


def _too_large(limit: int, status: int) -> FetchError:
    return FetchError(
        f"The response is larger than {limit:,} bytes", ErrorClass.TOO_LARGE, status_code=status
    )


def _to_int(value: str | None) -> int | None:
    return int(value) if value and re.fullmatch(r"[0-9]{1,18}", value) else None


def _range_total(value: str | None) -> int | None:
    """5000 from "bytes 0-99/5000"."""
    return _to_int(value.rpartition("/")[2].strip()) if value else None
