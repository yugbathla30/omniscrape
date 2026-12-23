"""The proxy Chromium runs behind: what it lets through, what it refuses, and that nothing stays open."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest

from omniscrape.net.guard_proxy import MAX_BLOCKED, GuardProxy
from omniscrape.net.ssrf import SsrfGuard


@asynccontextmanager
async def upstream(respond) -> AsyncIterator[tuple[int, list[bytes]]]:
    """Raw TCP server. `respond(head, reader, writer)` runs once per connection."""
    heads: list[bytes] = []

    async def connection(reader, writer):
        try:
            heads.append(await reader.readuntil(b"\r\n\r\n"))
            await respond(heads[-1], reader, writer)
        except (EOFError, OSError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(connection, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1], heads
    finally:
        server.close()


async def hello(head, reader, writer):
    writer.write(
        b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nKeep-Alive: timeout=9\r\nConnection: keep-alive\r\n\r\nhello"
    )
    await writer.drain()
    await reader.read()  # stays open, as a server that ignores "Connection: close"


async def to_loopback(host: str, port: int) -> list[str]:
    return ["127.0.0.1"]


@asynccontextmanager
async def proxy(*allow: str, resolver=to_loopback) -> AsyncIterator[tuple[GuardProxy, str]]:
    instance = GuardProxy(SsrfGuard(allow, resolver=resolver))
    url = await instance.start()
    try:
        yield instance, url
    finally:
        await instance.stop()
        assert not instance._tasks


async def talk(url: str, request: bytes, *, until: bytes | None = None) -> bytes:
    """Send bytes to the proxy and read the answer, to the end or to a marker."""
    host, port = url.removeprefix("http://").split(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    try:
        writer.write(request)
        async with asyncio.timeout(5):
            return await (reader.readuntil(until) if until else reader.read())
    finally:
        writer.close()


def status(answer: bytes) -> int:
    return int(answer.split(b" ")[1])


async def test_plain_http():
    async with upstream(hello) as (port, heads), proxy("site.test") as (guard_proxy, url):
        request = f"GET http://site.test:{port}/a?b=1 HTTP/1.1\r\nHost: wrong.test\r\nProxy-Connection: keep-alive\r\n"
        request += "Proxy-Authorization: Basic eA==\r\nX-Hop: 1\r\nConnection: X-Hop\r\nAccept: */*\r\n\r\n"
        answer = await talk(url, request.encode())
    assert answer.startswith(b"HTTP/1.1 200 OK\r\n") and answer.endswith(b"\r\n\r\nhello")
    assert b"Connection: close" in answer and b"eep-" not in answer
    sent = heads[0].decode()
    assert sent.startswith("GET /a?b=1 HTTP/1.1\r\n")
    assert f"Host: site.test:{port}\r\n" in sent and "Accept: */*" in sent and "Connection: close" in sent
    assert not any(word in sent for word in ("wrong.test", "Proxy-", "X-Hop"))
    assert guard_proxy.blocked == []
    assert 60 < guard_proxy.bytes_received < 200


async def test_tunnel():
    async def echo(head, reader, writer):
        writer.write(b"got " + head)
        await writer.drain()

    async with upstream(echo) as (port, _), proxy("site.test") as (guard_proxy, url):
        request = f"CONNECT site.test:{port} HTTP/1.1\r\nHost: site.test\r\n\r\n".encode() + b"secret\r\n\r\n"
        assert await talk(url, request) == b"HTTP/1.1 200 Connection established\r\n\r\ngot secret\r\n\r\n"
        assert guard_proxy.bytes_received == len(b"got secret\r\n\r\n")


@pytest.mark.parametrize(
    "target",
    [
        "127.0.0.1:443",
        "2130706433:443",
        "169.254.169.254:80",
        "[::1]:443",
        "::1:443",
        "[::ffff:10.0.0.1]:443",
        "localhost:443",
        "metadata.google.internal:80",
        "rebound.example.com:443",
        "example.com:22",
    ],
)
async def test_refused_tunnels(target):
    async with proxy() as (guard_proxy, url):
        answer = await talk(url, f"CONNECT {target} HTTP/1.1\r\n\r\n".encode())
        assert status(answer) == 403 and guard_proxy.blocked == [target]
        assert b"127.0.0.1" not in answer or target.startswith("127") or target[0] == "2"


@pytest.mark.parametrize(
    "target",
    [
        "http://127.0.0.1/",
        "http://0x7f.1/admin",
        "http://[fd00:ec2::254]/latest",
        "http://169.254.169.254/latest/meta-data/",
        "http://rebound.example.com/",
        "http://example.com:25/",
        "http://user:pw@example.com/",
        "ftp://example.com/",
        "/etc/passwd",
    ],
)
async def test_refused_requests(target):
    async with proxy() as (guard_proxy, url):
        answer = await talk(url, f"GET {target} HTTP/1.1\r\nHost: example.com\r\n\r\n".encode())
        assert status(answer) == 403 and guard_proxy.blocked == [target]


async def test_the_checked_address_is_the_one_connected_to(monkeypatch):
    answers = [["93.184.216.34"], ["127.0.0.1"]]
    connected = []

    async def rebinding(host, port):
        return answers.pop(0)

    async with proxy(resolver=rebinding) as (guard_proxy, url):
        open_connection = asyncio.open_connection

        async def record(host, port, **kwargs):
            if f":{port}" in url:
                return await open_connection(host, port, **kwargs)
            connected.append(host)
            raise ConnectionRefusedError

        monkeypatch.setattr(asyncio, "open_connection", record)
        assert status(await talk(url, b"CONNECT rebind.example.com:443 HTTP/1.1\r\n\r\n")) == 502
        assert status(await talk(url, b"CONNECT rebind.example.com:443 HTTP/1.1\r\n\r\n")) == 403
    assert connected == ["93.184.216.34"] and guard_proxy.blocked == ["rebind.example.com:443"]


@pytest.mark.parametrize(
    "request_bytes",
    [
        b"nonsense\r\n\r\n",
        b"GET http://site.test/\r\n\r\n",
        b"GET http://site.test/ HTTP/2\r\n\r\n",
        b"GET\nX: http://site.test/ HTTP/1.1\r\n\r\n",
        b"CONNECT site.test HTTP/1.1\r\n\r\n",
        b"CONNECT site.test:99999999 HTTP/1.1\r\n\r\n",
        b"GET https://site.test/ HTTP/1.1\r\n\r\n",
        b"GET http://site.test/ HTTP/1.1\r\nBad Header\r\n\r\n",
        b"GET http://site.test/ HTTP/1.1\r\nA: b\r\n folded\r\n\r\n",
        b"GET http://site.test/ HTTP/1.1\r\nA : b\r\n\r\n",
        b"GET http://site.test/ HTTP/1.1\r\nA: b\nInjected: c\r\n\r\n",
        b"POST http://site.test/ HTTP/1.1\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\n",
        b"POST http://site.test/ HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\n",
        b"POST http://site.test/ HTTP/1.1\r\nContent-Length: +1\r\n\r\n",
        b"POST http://site.test/ HTTP/1.1\r\nTransfer-Encoding: gzip, chunked\r\n\r\n",
    ],
)
async def test_malformed_requests(request_bytes):
    async with proxy("site.test") as (guard_proxy, url):
        assert status(await talk(url, request_bytes)) == 400
        assert not guard_proxy.blocked


async def test_oversized_headers():
    async with proxy("site.test") as (_, url):
        request = b"GET http://site.test/ HTTP/1.1\r\nA: " + b"a" * 200_000 + b"\r\n\r\n"
        try:
            assert status(await talk(url, request)) == 431
        except ConnectionResetError:
            pass  # the proxy closed while the client was still sending


async def test_request_bodies():
    bodies = []

    async def collect(head, reader, writer):
        if b"chunked" in head.lower():
            bodies.append(await reader.readuntil(b"0\r\n\r\n"))
        else:
            bodies.append(await reader.readexactly(4))
        writer.write(b"HTTP/1.1 204 No Content\r\n\r\n")

    async with upstream(collect) as (port, heads), proxy("site.test") as (_, url):
        start = f"POST http://site.test:{port}/ HTTP/1.1\r\n".encode()
        # What follows the body belongs to no request and must not reach the server.
        await talk(url, start + b"Content-Length: 4\r\n\r\nabcdGET http://evil/ HTTP/1.1\r\n\r\n")
        await talk(url, start + b"Transfer-Encoding: chunked\r\n\r\n3;x=y\r\nabc\r\n0\r\nT: 1\r\n\r\n")
    assert bodies == [b"abcd", b"3\r\nabc\r\n0\r\n\r\n"]
    assert len(heads) == 2


async def test_interim_responses_and_bad_response_headers():
    async def hints(head, reader, writer):
        writer.write(b"HTTP/1.1 103 Early Hints\r\nLink: </a>\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nbroken line\r\nX-A: 1\r\n\r\nbody")

    async with upstream(hints) as (port, _), proxy("site.test") as (_, url):
        answer = await talk(url, f"GET http://site.test:{port}/ HTTP/1.1\r\n\r\n".encode())
    assert answer.startswith(b"HTTP/1.1 103 Early Hints\r\nLink: </a>\r\n\r\nHTTP/1.1 200 OK\r\nX-A: 1\r\n")
    assert answer.endswith(b"\r\n\r\nbody") and b"broken" not in answer


async def test_servers_that_do_not_speak_http():
    async def nonsense(head, reader, writer):
        writer.write(b"SSH-2.0-OpenSSH\r\n\r\n")

    async def switches(head, reader, writer):
        writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: x\r\n\r\n")

    for respond in (nonsense, switches):
        async with upstream(respond) as (port, _), proxy("site.test") as (_, url):
            assert status(await talk(url, f"GET http://site.test:{port}/ HTTP/1.1\r\n\r\n".encode())) == 502


async def test_websocket_upgrade():
    async def socket(head, reader, writer):
        assert (
            b"Upgrade: websocket" in head
            and b"Connection: Upgrade" in head
            and b"Sec-WebSocket-Key: k" in head
        )
        writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
        while data := await reader.read(100):
            writer.write(data.upper())

    async with upstream(socket) as (port, _), proxy("site.test") as (_, url):
        host, proxy_port = url.removeprefix("http://").split(":")
        reader, writer = await asyncio.open_connection(host, int(proxy_port))
        writer.write(
            f"GET http://site.test:{port}/ws HTTP/1.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            "Sec-WebSocket-Key: k\r\n\r\n".encode()
        )
        assert b"101" in await reader.readuntil(b"\r\n\r\n")
        for word in (b"one", b"two"):
            writer.write(word)
            assert await reader.readexactly(3) == word.upper()
        writer.close()


async def test_unreachable_servers():
    async with upstream(hello) as (port, _):
        pass
    async with proxy("site.test") as (guard_proxy, url):
        assert status(await talk(url, f"CONNECT site.test:{port} HTTP/1.1\r\n\r\n".encode())) == 502
        assert not guard_proxy.blocked


async def test_works_for_a_real_client():
    async with upstream(hello) as (port, _), proxy("site.test") as (guard_proxy, url):
        async with httpx.AsyncClient(proxy=url, trust_env=False) as client:
            answers = await asyncio.gather(*(client.get(f"http://site.test:{port}/{i}") for i in range(20)))
            assert {a.text for a in answers} == {"hello"}
            assert (await client.get("http://127.0.0.1/")).status_code == 403
            with pytest.raises(httpx.ProxyError):
                await client.get("https://127.0.0.1/")
    assert guard_proxy.blocked == ["http://127.0.0.1/", "127.0.0.1:443"]


async def test_the_list_of_refusals_is_bounded():
    guard_proxy = GuardProxy(SsrfGuard())
    for i in range(MAX_BLOCKED + 5):
        guard_proxy._block(str(i))
    assert len(guard_proxy.blocked) == MAX_BLOCKED


async def test_stop_closes_everything():
    closed = asyncio.Event()

    async def silent(head, reader, writer):
        await reader.read()
        closed.set()

    async with upstream(silent) as (port, heads):
        before = len(asyncio.all_tasks())
        guard_proxy = GuardProxy(SsrfGuard(["site.test"], resolver=to_loopback))
        url = await guard_proxy.start()
        assert url.startswith("http://127.0.0.1:")
        with pytest.raises(RuntimeError):
            await guard_proxy.start()
        host, proxy_port = url.removeprefix("http://").split(":")
        tunnel, idle = [await asyncio.open_connection(host, int(proxy_port)) for _ in range(2)]
        tunnel[1].write(f"CONNECT site.test:{port} HTTP/1.1\r\n\r\nhi\r\n\r\n".encode())
        await tunnel[0].readuntil(b"\r\n\r\n")
        while not heads:
            await asyncio.sleep(0.005)
        await guard_proxy.stop()
        await guard_proxy.stop()
        async with asyncio.timeout(1):
            assert await tunnel[0].read() == b"" and await idle[0].read() == b""
            await closed.wait()
        with pytest.raises(OSError):
            await asyncio.open_connection(host, int(proxy_port))
        for _, writer in (tunnel, idle):
            writer.close()
        await asyncio.sleep(0.02)
        assert len(asyncio.all_tasks()) <= before
