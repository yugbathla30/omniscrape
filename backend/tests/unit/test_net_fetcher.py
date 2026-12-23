"""SafeFetcher against real sockets. Every server here runs on loopback inside the test."""

from __future__ import annotations

import asyncio
import base64
import datetime
import gzip
import ssl
import time
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from email.utils import format_datetime

import brotli
import httpcore
import pytest

from omniscrape.config import Settings
from omniscrape.contracts import AuthSpec
from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError, SsrfError
from omniscrape.net import transport
from omniscrape.net.decoding import decoder_for, detect_charset
from omniscrape.net.fetcher import SafeFetcher, parse_retry_after
from omniscrape.net.ssrf import SsrfGuard

HOSTS = ("site.test", "www.site.test", "api.site.test", "other.test", "notsite.test")


class Request:
    def __init__(self, target: str, headers: dict[str, str]):
        self.target = target
        self.headers = headers
        self.at = time.monotonic()


Handler = Callable[[Request, asyncio.StreamWriter], Awaitable[bytes | None]]


class Server:
    def __init__(self, port: int, scheme: str):
        self.port = port
        self.scheme = scheme
        self.requests: list[Request] = []

    def url(self, path: str = "/", host: str = "site.test") -> str:
        return f"{self.scheme}://{host}:{self.port}{path}"

    @property
    def paths(self) -> list[str]:
        return [r.target for r in self.requests if r.target != "/robots.txt"]


def reply(status: int = 200, body: bytes = b"", **headers: str) -> bytes:
    lines = [f"HTTP/1.1 {status} X", f"content-length: {len(body)}"]
    lines += [f"{name.replace('_', '-')}: {value}" for name, value in headers.items()]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


@asynccontextmanager
async def serve(handler: Handler, tls: ssl.SSLContext | None = None) -> AsyncIterator[Server]:
    """HTTP/1.1 server. The handler returns the raw response, or None after writing it itself, which ends the connection."""

    async def connection(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
                headers = {
                    k.lower(): v.strip() for k, _, v in (line.partition(":") for line in head[1:] if line)
                }
                request = Request(head[0].split(" ")[1], headers)
                server.requests.append(request)
                response = await handler(request, writer)
                if response is None:
                    break
                writer.write(response)
                await writer.drain()
        except (EOFError, OSError, ssl.SSLError):
            pass
        finally:
            writer.close()

    listener = await asyncio.start_server(connection, "127.0.0.1", 0, ssl=tls)
    server = Server(listener.sockets[0].getsockname()[1], "https" if tls else "http")
    try:
        yield server
    finally:
        listener.close()


async def to_loopback(host: str, port: int) -> list[str]:
    return ["127.0.0.1"]


def settings(**overrides) -> Settings:
    defaults = {
        "secret_key": "x" * 32,
        "min_crawl_delay_seconds": 0,
        "ssrf_allow_hosts": [],
        "max_retries": 2,
    }
    return Settings(_env_file=None, **(defaults | overrides))


@asynccontextmanager
async def fetching(
    guard: SsrfGuard | None = None, config: Settings | None = None, **options
) -> AsyncIterator[SafeFetcher]:
    guard = guard or SsrfGuard(allow_hosts=HOSTS, resolver=to_loopback)
    async with SafeFetcher(config or settings(), guard=guard, **options) as fetcher:
        fetcher.backoff_base = 0.01
        yield fetcher


async def failure(work: Awaitable[object]) -> FetchError:
    with pytest.raises(FetchError) as caught:
        await work
    return caught.value


def simple(status: int = 200, body: bytes = b"", **headers: str) -> Handler:
    async def handler(request: Request, writer: asyncio.StreamWriter) -> bytes:
        return reply(404) if request.target == "/robots.txt" else reply(status, body, **headers)

    return handler


# --------------------------------------------------------------------------- the ordinary case


async def test_a_page():
    body = "<html>é</html>".encode()
    async with (
        serve(simple(200, body, content_type="Text/HTML; Charset=UTF-8", x_a="1")) as server,
        fetching() as fetcher,
    ):
        result = await fetcher.fetch(
            server.url("/a?b=2&a=1&utm_source=x#top"), headers={"X-Mine": "1", "User-Agent": "fake"}
        )
    assert (result.status_code, result.body, result.text) == (200, body, "<html>é</html>")
    assert (result.content_type, result.charset, result.headers["x-a"]) == ("text/html", "utf-8", "1")
    assert result.url == result.final_url == server.url("/a?a=1&b=2")
    assert (result.redirects, result.attempts, result.truncated, result.not_modified) == ([], 1, False, False)
    sent = server.requests[-1].headers
    assert sent["host"] == f"site.test:{server.port}"
    assert sent["user-agent"].startswith("OmniscrapeBot/"), "callers can't pretend to be somebody else"
    assert sent["x-mine"] == "1"
    assert "br" in sent["accept-encoding"]


async def test_environment_proxies_are_ignored(monkeypatch):
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    async with serve(simple(200, b"direct")) as server, fetching() as fetcher:
        assert (await fetcher.fetch(server.url())).body == b"direct"


async def test_conditional_requests():
    async with serve(simple(304, etag='"v1"')) as server, fetching() as fetcher:
        result = await fetcher.fetch(server.url(), etag='"v1"', last_modified="Tue, 22 Dec 2026 10:00:00 GMT")
    assert result.not_modified and result.status_code == 304 and result.body == b""
    assert server.requests[-1].headers["if-none-match"] == '"v1"'
    assert server.requests[-1].headers["if-modified-since"] == "Tue, 22 Dec 2026 10:00:00 GMT"


async def test_connections_and_cookies_are_reused():
    peers = set()

    async def handler(request, writer):
        peers.add(writer.get_extra_info("peername"))
        return reply(200, b"ok", set_cookie="session=1; Path=/") if request.target == "/one" else reply(404)

    async with serve(handler) as server, fetching() as fetcher:
        await fetcher.fetch(server.url("/one"))
        await failure(fetcher.fetch(server.url("/two")))
        await failure(fetcher.fetch(server.url("/three", host="other.test")))
    assert server.requests[-3].headers["cookie"] == "session=1"
    assert "cookie" not in server.requests[-1].headers
    assert len(peers) == 2, "one connection per site, also after an error"


@pytest.mark.parametrize(
    ("status", "headers", "expected"),
    [
        (400, {}, ErrorClass.CLIENT_ERROR),
        (401, {}, ErrorClass.AUTH_REQUIRED),
        (402, {}, ErrorClass.PAYWALL),
        (403, {}, ErrorClass.REFUSED),
        (451, {}, ErrorClass.REFUSED),
        (403, {"www_authenticate": "Bearer"}, ErrorClass.AUTH_REQUIRED),
        (403, {"cf_mitigated": "challenge"}, ErrorClass.CAPTCHA),
        (404, {}, ErrorClass.NOT_FOUND),
        (410, {}, ErrorClass.NOT_FOUND),
        (418, {}, ErrorClass.CLIENT_ERROR),
        (429, {}, ErrorClass.RATE_LIMITED),
        (500, {}, ErrorClass.SERVER_ERROR),
        (503, {"cf_mitigated": "challenge"}, ErrorClass.CAPTCHA),
        (599, {}, ErrorClass.SERVER_ERROR),
        (300, {}, ErrorClass.CLIENT_ERROR),
        (302, {}, ErrorClass.CLIENT_ERROR),
    ],
)
async def test_statuses(status, headers, expected):
    async with serve(simple(status, b"body", **headers)) as server, fetching() as fetcher:
        error = await failure(fetcher.fetch(server.url("/x"), retries=0))
    assert (error.error_class, error.status_code, error.url) == (expected, status, server.url("/x"))


async def test_unusable_addresses():
    async with fetching() as fetcher:
        assert (await failure(fetcher.fetch("not a url"))).error_class is ErrorClass.SSRF_BLOCKED
        assert (
            await failure(fetcher.fetch("https://user:pw@site.test/"))
        ).error_class is ErrorClass.SSRF_BLOCKED
        assert (
            await failure(fetcher.fetch("https://site.test/" + "a" * 9000))
        ).error_class is ErrorClass.CLIENT_ERROR


async def test_header_injection_is_refused():
    async with serve(simple()) as server, fetching() as fetcher:
        error = await failure(fetcher.fetch(server.url(), headers={"X-A": "1\r\nX-B: 2"}))
        assert error.error_class is ErrorClass.CLIENT_ERROR
        assert (
            await failure(fetcher.fetch(server.url(), headers={"X-A": "é"}))
        ).error_class is ErrorClass.CLIENT_ERROR
    assert not server.paths


# --------------------------------------------------------------------------- where it may connect


async def test_private_addresses_are_never_contacted():
    async with serve(simple()) as server:
        async with fetching(SsrfGuard(allowed_ports=[server.port], resolver=to_loopback)) as fetcher:
            for url in (
                server.url(host="127.0.0.1"),
                server.url(host="site.test"),
                server.url(host="0x7f.1"),
            ):
                with pytest.raises(SsrfError):
                    await fetcher.fetch(url)
    assert not server.requests, "not even robots.txt"


@pytest.mark.parametrize(
    "location",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:{port}/secret",
        "http://localhost:{port}/secret",
        "//2130706433:{port}/secret",
        "http://[::ffff:127.0.0.1]:{port}/secret",
        "http://intern.test:{port}/secret",
        "http://user:pw@site.test:{port}/secret",
        "file:///etc/passwd",
        "ftp://site.test/",
        "http://site.test:22/",
    ],
)
async def test_redirects_to_forbidden_addresses(location):
    async def handler(request, writer):
        if request.target == "/robots.txt":
            return reply(404)
        return (
            reply(302, location=location.format(port=server.port))
            if request.target == "/"
            else reply(200, b"secret")
        )

    async with serve(handler) as server:
        guard = SsrfGuard([f"site.test:{server.port}"], [80, 443, server.port], resolver=to_loopback)
        async with fetching(guard) as fetcher:
            with pytest.raises(SsrfError):
                await fetcher.fetch(server.url())
    assert server.paths == ["/"]


async def test_dns_rebinding(monkeypatch):
    """The name is public when it is checked and private a moment later. The connection must go to the checked address, and
    the next one must be checked again."""
    answers = [["93.184.216.34"], ["127.0.0.1"]]
    connected: list[str] = []

    async def rebinding(host: str, port: int) -> list[str]:
        return answers.pop(0)

    async def connect(self, host, port, *args, **kwargs):
        connected.append(host)
        raise httpcore.ConnectError("unreachable in this test")

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    async with fetching(SsrfGuard(resolver=rebinding)) as fetcher:
        with pytest.raises(SsrfError):
            await fetcher.fetch("https://rebind.example.com/", respect_robots=False)
    assert connected == ["93.184.216.34"]
    assert not answers, "one lookup per connection, none after the check"


async def test_every_address_is_tried(monkeypatch):
    async def two(host: str, port: int) -> list[str]:
        return ["127.0.0.2", "127.0.0.1"]

    async with (
        serve(simple(200, b"ok")) as server,
        fetching(SsrfGuard(["site.test"], resolver=two)) as fetcher,
    ):
        assert (await fetcher.fetch(server.url(), retries=0)).body == b"ok"


def certificate(tmp_path, *names: str) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """(server context, client context that trusts it)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "cert.pem"
    pem.write_bytes(
        cert.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    server = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server.load_cert_chain(pem)
    return server, ssl.create_default_context(cafile=pem)


async def test_certificates_are_checked_against_the_name(tmp_path, monkeypatch):
    server_tls, client_tls = certificate(tmp_path, "site.test")
    async with serve(simple(200, b"safe"), tls=server_tls) as server:
        async with fetching() as fetcher:  # unknown authority
            error = await failure(fetcher.fetch(server.url()))
            assert error.error_class is ErrorClass.TLS and "self-signed" in error.message
        monkeypatch.setattr(transport, "tls_context", lambda: client_tls)
        async with fetching() as fetcher:
            assert (await fetcher.fetch(server.url())).body == b"safe"
            error = await failure(fetcher.fetch(server.url(host="other.test")))
            assert error.error_class is ErrorClass.TLS and "other.test" in error.message


# --------------------------------------------------------------------------- redirects and credentials


async def test_redirects_are_followed():
    async def handler(request, writer):
        hops = {"/a": "/b?utm_source=keep&z=1&a=2", "/b?utm_source=keep&z=1&a=2": "c"}
        if location := hops.get(request.target):
            return reply(301, location=location)
        return reply(200, b"end") if request.target == "/c" else reply(404)

    async with serve(handler) as server, fetching() as fetcher:
        result = await fetcher.fetch(server.url("/a"))
    assert result.body == b"end"
    assert (result.url, result.final_url) == (server.url("/a"), server.url("/c"))
    assert result.redirects == [server.url("/a"), server.url("/b?utm_source=keep&z=1&a=2")]
    assert result.attempts == 1


async def test_redirect_loops_end():
    async with (
        serve(simple(302, location="/again")) as server,
        fetching(config=settings(max_redirects=3)) as fetcher,
    ):
        error = await failure(fetcher.fetch(server.url("/start")))
    assert error.error_class is ErrorClass.TOO_MANY_REDIRECTS
    assert len(server.paths) == 4


async def test_every_hop_is_checked_for_scope_and_robots():
    async def handler(request, writer):
        if request.target == "/robots.txt":
            return reply(200, b"User-agent: *\nDisallow: /private")
        targets = {"/out": server.url("/", host="other.test"), "/in": "/private/x"}
        return reply(302, location=targets[request.target]) if request.target in targets else reply(200)

    async with serve(handler) as server, fetching(scope=lambda url: "//site.test" in url) as fetcher:
        assert (await failure(fetcher.fetch(server.url("/out")))).error_class is ErrorClass.OUT_OF_SCOPE
        assert (await failure(fetcher.fetch(server.url("/in")))).error_class is ErrorClass.ROBOTS_DISALLOWED
        assert (
            await failure(fetcher.fetch(server.url("/", "other.test")))
        ).error_class is ErrorClass.OUT_OF_SCOPE
        assert (await fetcher.fetch(server.url("/out"), check_scope=False)).status_code == 200
        assert (await fetcher.fetch(server.url("/in"), respect_robots=False)).status_code == 200


@pytest.mark.parametrize(
    ("auth", "name", "value"),
    [
        (AuthSpec("site.test", "bearer", "s3cret"), "authorization", "Bearer s3cret"),
        (
            AuthSpec("site.test", "basic", "joe:pw"),
            "authorization",
            "Basic " + base64.b64encode(b"joe:pw").decode(),
        ),
        (AuthSpec("https://Site.test/x", "header", "s3cret", "X-Api-Key"), "x-api-key", "s3cret"),
    ],
)
async def test_credentials_go_to_their_domain_only(auth, name, value):
    async with serve(simple()) as server, fetching(auth=auth) as fetcher:
        for host, expected in {
            "site.test": value,
            "api.site.test": value,
            "other.test": None,
            "notsite.test": None,
        }.items():
            await fetcher.fetch(server.url("/x", host=host))
            assert server.requests[-1].headers.get(name) == expected, host
            assert name not in server.requests[-2].headers, "robots.txt is fetched without"
        await fetcher.fetch(server.url("/y"), headers={name.upper(): "mine"})
        assert server.requests[-1].headers[name] == value


async def test_credentials_are_dropped_on_redirects_elsewhere():
    async def handler(request, writer):
        targets = {
            "/away": server.url("/back", host="other.test"),
            "/back": server.url("/end"),
            "/sub": server.url("/end", host="api.site.test"),
        }
        return reply(307, location=targets[request.target]) if request.target in targets else reply(200)

    mine = {"Cookie": "a=1", "X-Token": "t", "Accept-Language": "de"}
    async with serve(handler) as server, fetching(auth=AuthSpec("site.test", "bearer", "s3cret")) as fetcher:
        await fetcher.fetch(server.url("/sub"), headers=mine, respect_robots=False)
        assert [r.headers.get("authorization") for r in server.requests] == ["Bearer s3cret"] * 2
        assert server.requests[-1].headers["x-token"] == "t"

        server.requests.clear()
        await fetcher.fetch(server.url("/away"), headers=mine, respect_robots=False)
    first, *rest = (r.headers for r in server.requests)
    assert first["authorization"] == "Bearer s3cret" and first["cookie"] == "a=1" and first["x-token"] == "t"
    assert len(rest) == 2
    for headers in rest:  # also back on the first site: the detour chose this address, not the user
        assert not {"authorization", "cookie", "x-token"} & headers.keys()
        assert headers["accept-language"] == "de"


async def test_credentials_need_https(tmp_path, monkeypatch):
    server_tls, client_tls = certificate(tmp_path, "site.test")
    monkeypatch.setattr(transport, "tls_context", lambda: client_tls)
    auth = AuthSpec("site.test", "bearer", "s3cret")

    async def secure_handler(request, writer):
        return reply(302, location=plain.url("/plain")) if request.target == "/down" else reply(200)

    async with serve(simple()) as plain, serve(secure_handler, tls=server_tls) as secure:
        async with fetching(auth=auth) as fetcher:
            await fetcher.fetch(secure.url("/down"), headers={"X-Token": "t"}, respect_robots=False)
            assert secure.requests[-1].headers["authorization"] == "Bearer s3cret"
            assert not {"authorization", "x-token"} & plain.requests[-1].headers.keys()
        # Without an exemption for the host, a plain http address never gets the secret in the first place.
        strict = SsrfGuard(resolver=to_loopback)
        monkeypatch.setattr(strict, "resolve", to_loopback)
        monkeypatch.setattr(strict, "check_url", lambda url: None)
        async with fetching(strict, auth=auth) as fetcher:
            await fetcher.fetch(plain.url("/x"), respect_robots=False)
            assert "authorization" not in plain.requests[-1].headers
            await fetcher.fetch(secure.url("/x"), respect_robots=False)
            assert secure.requests[-1].headers["authorization"] == "Bearer s3cret"


async def test_a_public_suffix_is_no_credential_domain():
    guard = SsrfGuard(["a.co.uk"], resolver=to_loopback)
    async with (
        serve(simple()) as server,
        fetching(guard, auth=AuthSpec("co.uk", "bearer", "s3cret")) as fetcher,
    ):
        await fetcher.fetch(server.url("/", host="a.co.uk"))
    assert "authorization" not in server.requests[-1].headers


# --------------------------------------------------------------------------- retries


def flaky(failures: int, bad: bytes | None, good: bytes = reply(200, b"ok")) -> Handler:
    remaining = [failures]

    async def handler(request, writer):
        if request.target == "/robots.txt":
            return reply(404)
        if remaining[0]:
            remaining[0] -= 1
            return bad
        return good

    return handler


@pytest.mark.parametrize(
    "bad",
    [
        reply(503),
        reply(500),
        reply(429),
        None,
        b"nonsense\r\n\r\n",
        b"HTTP/1.1 200 X\r\ncontent-length: 9\r\n\r\nshort",
    ],
)
async def test_transient_failures_are_retried_with_backoff(bad):
    seen = []

    def on_retry(url: str, attempt: int, wait: float, error: Exception) -> None:
        seen.append((url, attempt, wait, error))

    handler = flaky(2, bad)

    async def closing(request, writer):  # so that a short body ends instead of waiting for more
        response = await handler(request, writer)
        if response == bad:
            writer.write(response or b"")
            return None
        return response

    async with serve(closing) as server, fetching(on_retry=on_retry) as fetcher:
        fetcher.backoff_base = 0.04
        started = time.monotonic()
        result = await fetcher.fetch(server.url("/x"))
    assert (result.body, result.attempts, len(server.paths)) == (b"ok", 3, 3)
    assert [(url, attempt) for url, attempt, _, _ in seen] == [(server.url("/x"), 1), (server.url("/x"), 2)]
    assert 0.02 <= seen[0][2] <= 0.04 <= seen[1][2] <= 0.08
    assert all(isinstance(error, FetchError) and error.transient for *_, error in seen)
    assert time.monotonic() - started >= seen[0][2] + seen[1][2]


async def test_retries_run_out():
    async with serve(simple(503)) as server, fetching() as fetcher:
        assert (await failure(fetcher.fetch(server.url("/x")))).status_code == 503
        assert len(server.paths) == 3
        await failure(fetcher.fetch(server.url("/y"), retries=0))
        assert server.paths.count("/y") == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410])
async def test_final_answers_are_not_retried(status):
    async with serve(simple(status)) as server, fetching() as fetcher:
        await failure(fetcher.fetch(server.url("/x")))
    assert len(server.paths) == 1


async def test_retry_after_is_honoured():
    handler = flaky(1, reply(429, retry_after="1"))
    async with serve(handler) as server, fetching() as fetcher:
        result = await fetcher.fetch(server.url("/x"))
    first, second = (r for r in server.requests if r.target == "/x")
    assert result.attempts == 2
    assert 0.95 <= second.at - first.at < 2


async def test_long_retry_after_is_handed_to_the_caller():
    async with serve(simple(503, retry_after="120")) as server, fetching() as fetcher:
        error = await failure(fetcher.fetch(server.url("/x")))
        assert (error.error_class, error.retry_after) == (ErrorClass.SERVER_ERROR, 120)
        # The whole site is left alone now, and nobody hangs for two minutes to find out.
        error = await failure(fetcher.fetch(server.url("/y")))
        assert error.error_class is ErrorClass.RATE_LIMITED and 115 < error.retry_after <= 120
    assert server.paths == ["/x"]


def test_retry_after_values():
    now = datetime.datetime.now(datetime.UTC)
    assert parse_retry_after("7") == 7
    assert parse_retry_after(" 1.5 ") == 1.5
    assert 58 < parse_retry_after(format_datetime(now + datetime.timedelta(seconds=60), usegmt=True)) <= 60
    past = format_datetime(now - datetime.timedelta(seconds=60), usegmt=True)
    for value in (None, "", "0", "-5", "inf", "nan", "1e9", "soon", past, "9" * 400):
        assert parse_retry_after(value) is None, value


async def test_the_slot_is_free_during_backoff():
    async def handler(request, writer):
        return reply(503) if request.target == "/bad" else reply(200)

    async with serve(handler) as server, fetching(max_concurrency=1) as fetcher:
        fetcher.backoff_base = 1.0
        bad = asyncio.create_task(fetcher.fetch(server.url("/bad"), respect_robots=False))
        while not server.requests:
            await asyncio.sleep(0.005)
        started = time.monotonic()
        await fetcher.fetch(server.url("/good"), respect_robots=False)
        assert time.monotonic() - started < 0.4
        bad.cancel()


async def test_delay_and_concurrency_limits():
    active = peak = 0

    async def handler(request, writer):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.1)
        active -= 1
        return reply(200)

    async with serve(handler) as server, fetching(max_concurrency=2, crawl_delay=0.03) as fetcher:
        await asyncio.gather(*(fetcher.fetch(server.url(f"/{i}"), respect_robots=False) for i in range(6)))
    starts = sorted(r.at for r in server.requests)
    assert peak == 2
    assert min(b - a for a, b in zip(starts, starts[1:], strict=False)) >= 0.025


async def test_missing_names_fail_at_once():
    import socket

    lookups = 0

    async def unknown(host: str, port: int) -> list[str]:
        nonlocal lookups
        lookups += 1
        raise socket.gaierror(socket.EAI_NONAME, "unknown")

    async with fetching(SsrfGuard(resolver=unknown)) as fetcher:
        error = await failure(fetcher.fetch("https://missing.example.com/"))
        assert error.error_class is ErrorClass.DNS, "not a robots.txt error"
        assert lookups == 1


async def test_nobody_listening():
    async with serve(simple()) as server:
        pass
    async with fetching() as fetcher:
        assert (await failure(fetcher.fetch(server.url()))).error_class is ErrorClass.CONNECTION


# --------------------------------------------------------------------------- time and size


async def test_timeouts_cover_slow_trickles():
    async def handler(request, writer):
        if request.target == "/silent":
            await asyncio.sleep(5)
        writer.write(b"HTTP/1.1 200 X\r\ncontent-length: 1000\r\n\r\n")
        for _ in range(100):  # never idle for long, and never done
            writer.write(b".")
            await writer.drain()
            await asyncio.sleep(0.05)
        return None

    async with serve(handler) as server, fetching(timeout=0.3) as fetcher:
        for path in ("/silent", "/trickle"):
            started = time.monotonic()
            error = await failure(fetcher.fetch(server.url(path), retries=0, respect_robots=False))
            assert error.error_class is ErrorClass.TIMEOUT
            assert time.monotonic() - started < 1


def chunked(*parts: bytes, **headers: str) -> bytes:
    lines = [
        "HTTP/1.1 200 X",
        "transfer-encoding: chunked",
        *(f"{k.replace('_', '-')}: {v}" for k, v in headers.items()),
    ]
    return (
        "\r\n".join(lines).encode()
        + b"\r\n\r\n"
        + b"".join(b"%x\r\n%s\r\n" % (len(p), p) for p in parts)
        + b"0\r\n\r\n"
    )


def bomb(kind: str, size: int) -> bytes:
    if kind == "br":
        return brotli.compress(b"\0" * size, quality=5)
    compressor = zlib.compressobj(9, wbits={"gzip": 31, "deflate": 15}[kind])
    return (
        b"".join(compressor.compress(b"\0" * 1_000_000) for _ in range(size // 1_000_000))
        + compressor.flush()
    )


async def serve_raw(response: bytes):
    async def handler(request, writer):
        return reply(404) if request.target == "/robots.txt" else response

    return handler


async def test_size_limits():
    page = b"x" * 5000
    for response in (reply(200, page), chunked(page), chunked(gzip.compress(page), content_encoding="gzip")):
        async with serve(await serve_raw(response)) as server, fetching() as fetcher:
            assert (await fetcher.fetch(server.url(), max_bytes=5000)).body == page
            error = await failure(fetcher.fetch(server.url(), max_bytes=4999))
            assert (error.error_class, error.status_code) == (ErrorClass.TOO_LARGE, 200)
    assert (await failure_with_default_limit()).error_class is ErrorClass.TOO_LARGE


async def failure_with_default_limit() -> FetchError:
    async with (
        serve(simple(200, b"x" * 5000)) as server,
        fetching(config=settings(max_page_bytes=1000)) as fetcher,
    ):
        return await failure(fetcher.fetch(server.url()))


@pytest.mark.parametrize("kind", ["gzip", "deflate", "br"])
async def test_decompression_bombs(kind):
    """A few KB that inflate to 200 MB. Neither the body nor any single piece may get near that size."""
    packed = bomb(kind, 200_000_000)
    assert len(packed) < 300_000
    assert max(map(len, decoder_for(kind).feed(packed))) <= 256 * 1024
    async with (
        serve(await serve_raw(reply(200, packed, content_encoding=kind))) as server,
        fetching() as fetcher,
    ):
        started = time.monotonic()
        error = await failure(fetcher.fetch(server.url(), max_bytes=1_000_000))
        assert error.error_class is ErrorClass.TOO_LARGE
        assert time.monotonic() - started < 1
        assert len((await fetcher.fetch(server.url(), first_bytes=1000)).body) == 1000


async def test_streams_that_inflate_to_nothing():
    """Empty deflate blocks forever: no output to count, so the compressed bytes have to count."""
    header = gzip.compress(b"")[:10]

    async def handler(request, writer):
        writer.write(b"HTTP/1.1 200 X\r\ncontent-encoding: gzip\r\n\r\n" + header)
        while not writer.is_closing():
            writer.write(b"\x00\x00\x00\xff\xff" * 10_000)
            await writer.drain()
        return None

    async with serve(handler) as server, fetching() as fetcher:
        error = await failure(fetcher.fetch(server.url(), max_bytes=100_000, respect_robots=False))
    assert error.error_class is ErrorClass.TOO_LARGE


@pytest.mark.parametrize(
    ("encoding", "body", "expected"),
    [
        ("gzip", gzip.compress(b"one ") + gzip.compress(b"two") + b"\0\0", b"one two"),
        ("deflate", zlib.compress(b"with header"), b"with header"),
        ("deflate", zlib.compress(b"without header")[2:-4], b"without header"),
        ("br", brotli.compress(b"brotli"), b"brotli"),
        ("identity", b"plain", b"plain"),
        ("gzip", b"", b""),
        ("gzip", b"not gzip", ErrorClass.PARSE_ERROR),
        ("br", b"\xff\xff\xff\xff", ErrorClass.PARSE_ERROR),
        ("gzip", gzip.compress(b"a" * 1000)[:-12], ErrorClass.CONNECTION),
        ("zstd", b"?", ErrorClass.UNSUPPORTED_CONTENT),
        ("gzip, gzip", b"?", ErrorClass.UNSUPPORTED_CONTENT),
    ],
)
async def test_content_encodings(encoding, body, expected):
    async with (
        serve(await serve_raw(reply(200, body, content_encoding=encoding))) as server,
        fetching() as fetcher,
    ):
        work = fetcher.fetch(server.url(), retries=0)
        if isinstance(expected, bytes):
            assert (await work).body == expected
        else:
            assert (await failure(work)).error_class is expected


def test_decoders_do_not_depend_on_packet_borders():
    data = b"".join(b"%d," % i for i in range(20_000))
    raw = zlib.compress(data)[2:-4]
    streams = {
        "gzip": gzip.compress(data[:999]) + gzip.compress(data[999:]),
        "deflate": raw,
        "br": brotli.compress(data),
    }
    for kind, packed in streams.items():
        for size in (1, 7, 4096, len(packed)):
            decoder = decoder_for(kind)
            pieces = [p for i in range(0, len(packed), size) for p in decoder.feed(packed[i : i + size])]
            decoder.finish()
            assert b"".join(pieces) == data, (kind, size)


async def test_first_bytes():
    data = bytes(range(256)) * 40
    sent = 0

    async def handler(request, writer):
        nonlocal sent
        if request.target == "/range":
            end = int(request.headers["range"].removeprefix("bytes=0-"))
            part = data[: end + 1]
            return reply(206, part, content_range=f"bytes 0-{len(part) - 1}/{len(data)}")
        if request.target == "/small":
            return reply(200, b"tiny")
        writer.write(b"HTTP/1.1 200 X\r\n\r\n")  # ignores the range and never ends
        while not writer.is_closing():
            writer.write(data)
            sent += len(data)
            await writer.drain()
        return None

    async with serve(handler) as server, fetching() as fetcher:
        for path in ("/range", "/endless"):
            result = await fetcher.fetch(server.url(path), first_bytes=1000, respect_robots=False)
            assert result.body == data[:1000] and result.truncated
        small = await fetcher.fetch(server.url("/small"), first_bytes=1000, respect_robots=False)
        assert small.body == b"tiny" and not small.truncated
    assert server.requests[0].headers["range"] == "bytes=0-999"
    assert server.requests[0].headers["accept-encoding"] == "identity"
    assert sent < 10_000_000


@pytest.mark.parametrize(
    ("content_type", "body", "charset", "text"),
    [
        ("text/html; charset=utf-8", b"\xef\xbb\xbfhi", "utf-8-sig", "hi"),
        ('text/html; charset="ISO-8859-1"', b"\x93hi\x94", "cp1252", "“hi”"),
        ("text/html; charset=latin1", b"\x81", "latin-1", "\x81"),
        (
            "text/html; charset=windows-1251",
            b'<meta charset="utf-8">\xcf',
            "cp1251",
            '<meta charset="utf-8">П',
        ),
        ("text/html; charset=nonsense", b'<META content="a" charset=Shift_JIS >\x82\xa0', "cp932", None),
        ("text/html", b"\xff\xfeh\0i\0", "utf-16", "hi"),
        (
            "text/html",
            b'<meta http-equiv="Content-Type" content="text/html; charset=gb2312">\xc4\xe3',
            "gb18030",
            None,
        ),
        ("text/html", b'<meta charset="utf-16le">', "utf-8", None),
        ("application/xml", b'<?xml version="1.0" encoding="koi8-r"?>\xc1', "koi8-r", None),
        ("text/html; charset=unicode_escape", b"\\x41", None, "\\x41"),
        ("text/html; charset=utf-7", b"+ADw-", None, "+ADw-"),
        ("text/html", "é".encode(), None, "é"),
        ("image/jpeg", b"\xff\xfe\0\0", None, None),
        ("", b"", None, ""),
    ],
)
async def test_charsets(content_type, body, charset, text):
    assert detect_charset(content_type, body) == charset
    if text is not None:
        async with (
            serve(await serve_raw(reply(200, body, content_type=content_type))) as server,
            fetching() as fetcher,
        ):
            assert (await fetcher.fetch(server.url())).text == text


async def test_cancelling_a_fetch_frees_everything():
    async def handler(request, writer):
        await asyncio.sleep(10)

    async with serve(handler) as server, fetching(max_concurrency=1, timeout=5) as fetcher:
        for _ in range(3):
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.05):
                    await fetcher.fetch(server.url("/x"), respect_robots=False)
        assert len(server.requests) == 3, "a cancelled fetch must not keep its place"


async def test_a_key_in_the_query_string_is_sent_but_never_shown():
    """FRED, Alpha Vantage and others want `?api_key=`. It must not reach results, logs, redirects or other hosts."""
    auth = AuthSpec("site.test", "query", "s3cret", "api_key")

    async def handler(request, writer):
        if request.target.startswith("/start"):
            return reply(302, location="/data?series=GDP&api_key=s3cret")
        if request.target.startswith("/away"):
            return reply(302, location=f"http://other.test:{server.port}/taken")
        return reply(200, b"{}", content_type="application/json")

    async with serve(handler) as server, fetching(auth=auth) as f:
        result = await f.fetch(server.url("/start?series=GDP"), respect_robots=False)
        assert server.paths == ["/start?series=GDP&api_key=s3cret", "/data?series=GDP&api_key=s3cret"]
        assert "s3cret" not in f"{result.url} {result.final_url} {result.redirects} {result.headers}"
        await f.fetch(server.url("/away"), respect_robots=False, check_scope=False)
        assert server.paths[-1] == "/taken"


async def test_failures_do_not_reveal_a_key_in_the_query_string():
    async def handler(request, writer):
        return reply(500)

    seen = []
    async with (
        serve(handler) as server,
        fetching(
            auth=AuthSpec("site.test", "query", "s3cret", "key"), on_retry=lambda *a: seen.append(a)
        ) as f,
    ):
        with pytest.raises(FetchError) as caught:
            await f.fetch(server.url("/x"), respect_robots=False, retries=1)
    assert seen and "s3cret" not in f"{caught.value} {caught.value.url} {seen}"
