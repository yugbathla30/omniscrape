"""Loopback forward proxy that Chromium is launched behind, so the browser obeys the same address rules as SafeFetcher.

A page can request anything: subresources, redirects, WebSockets, names that change their address. All of it arrives here as
a host and port, is resolved and checked by the SSRF guard, and goes to exactly the address that was checked.

Chromium doesn't send loopback addresses to a proxy, and WebRTC and QUIC don't use one. `CHROMIUM_FLAGS` closes those gaps
and has to be passed whenever the browser is launched behind this proxy.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Coroutine
from typing import Any
from urllib.parse import urlsplit

from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError, SsrfError
from omniscrape.net.ssrf import SsrfGuard

log = logging.getLogger(__name__)

CHROMIUM_FLAGS = (
    "--proxy-bypass-list=<-loopback>",
    "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--dns-prefetch-disable",
)

CONNECT_TIMEOUT = 15.0
HEAD_TIMEOUT = 30.0
MAX_HEAD_BYTES = 128 * 1024
MAX_CONNECTIONS = 256
MAX_BLOCKED = 1000  # a hostile page can try addresses all day
_PIECE = 64 * 1024

# Meant for one connection, not for the next server.
_HOP_BY_HOP = frozenset(
    {"connection", "keep-alive", "proxy-connection", "proxy-authorization", "te", "trailer", "upgrade"}
)

Headers = list[tuple[str, str]]
Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]


class _Refused(Exception):
    """The request can't be served. Carries the status for the browser."""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


class GuardProxy:
    def __init__(self, guard: SsrfGuard):
        self._guard = guard
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self.bytes_received = 0  # from servers, as sent over the network
        self.blocked: list[str] = []  # refused URLs, or host:port for tunnels

    async def start(self) -> str:
        """Listen on a free loopback port and return the proxy URL."""
        if self._server is not None:
            raise RuntimeError("The proxy is already running")
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=MAX_HEAD_BYTES)
        port = self._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"

    async def stop(self) -> None:
        """Close the port and every connection. Safe to call twice."""
        server, self._server = self._server, None
        if server is None:
            return
        server.close()
        while self._tasks:
            for task in self._tasks:
                task.cancel()
            await asyncio.wait(set(self._tasks))
        await server.wait_closed()

    # ----------------------------------------------------------------------- connections

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Not a coroutine, so asyncio doesn't create a task of its own that stop() couldn't find.
        if self._server is None or len(self._tasks) >= MAX_CONNECTIONS:
            writer.transport.abort()
            return
        task = asyncio.get_running_loop().create_task(self._serve(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await self._handle(reader, writer)
        except _Refused as refused:
            await _reply(writer, refused)
        except (OSError, EOFError, TimeoutError):
            pass  # either side went away, which is normal when a page is closed
        except Exception:
            log.exception("Unexpected error in the guard proxy")
        finally:
            await _close(writer)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with asyncio.timeout(HEAD_TIMEOUT):
            start_line, headers = await _read_head(reader, strict=True)
        parts = start_line.split(" ")
        if len(parts) != 3 or not parts[0].isalpha() or parts[2] not in ("HTTP/1.1", "HTTP/1.0"):
            raise _Refused(400, "Bad request line")
        method, target, _ = parts
        if method == "CONNECT":
            await self._tunnel(target, reader, writer)
        else:
            await self._forward(method, target, headers, reader, writer)

    async def _connect(self, host: str, port: int, label: str) -> Streams:
        """Connect to a verified address. Refusals are recorded under `label`."""
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                addresses = await self._guard.resolve(host, port)
                for i, address in enumerate(addresses):
                    try:
                        async with asyncio.timeout(CONNECT_TIMEOUT / (len(addresses) - i)):
                            return await asyncio.open_connection(address, port, limit=MAX_HEAD_BYTES)
                    except OSError:  # includes TimeoutError
                        continue
        except SsrfError as exc:
            self._block(label)
            raise _Refused(403, exc.message) from exc
        except FetchError as exc:
            raise _Refused(502 if exc.error_class is ErrorClass.DNS else 500, exc.message) from exc
        except TimeoutError as exc:
            raise _Refused(504, f"Connecting to {host} timed out") from exc
        raise _Refused(502, f"{host} could not be reached")

    def _count(self, size: int) -> None:
        self.bytes_received += size

    def _block(self, label: str) -> None:
        log.warning("Browser request refused: %s", label[:300])
        if len(self.blocked) < MAX_BLOCKED:
            self.blocked.append(label[:2048])

    # ----------------------------------------------------------------------- CONNECT

    async def _tunnel(self, target: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        host, separator, port = target.rpartition(":")
        if not separator or not (port.isascii() and port.isdigit()) or len(port) > 5:
            raise _Refused(400, "CONNECT needs host:port")
        upstream_reader, upstream_writer = await self._connect(host, int(port), target)
        try:
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            await self._splice(reader, writer, upstream_reader, upstream_writer)
        finally:
            await _close(upstream_writer)

    async def _splice(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        upstream_reader: asyncio.StreamReader,
        upstream_writer: asyncio.StreamWriter,
    ) -> None:
        """Copy both ways until the server is done or the browser hangs up."""
        await _first_finished(
            self._copy(reader, upstream_writer), self._copy(upstream_reader, writer, received=True)
        )

    async def _copy(
        self, source: asyncio.StreamReader, sink: asyncio.StreamWriter, *, received: bool = False
    ) -> None:
        while data := await source.read(_PIECE):
            if received:
                self._count(len(data))
            sink.write(data)
            await sink.drain()

    # ----------------------------------------------------------------------- plain HTTP

    async def _forward(
        self,
        method: str,
        target: str,
        headers: Headers,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """One request per connection. Both sides are told so, which keeps the framing simple and hard to confuse."""
        try:
            self._guard.check_url(target)
            url = urlsplit(target)
            host, port = url.hostname or "", url.port or 80
        except SsrfError as exc:
            self._block(target)
            raise _Refused(403, exc.message) from exc
        except ValueError as exc:
            raise _Refused(400, "Bad address") from exc
        if url.scheme.lower() != "http":
            raise _Refused(400, "Use CONNECT for https")
        length = _body_length(headers)
        upgrade = next((value for name, value in headers if name.lower() == "upgrade"), "")
        upgrade = upgrade if upgrade.lower() == "websocket" else ""

        upstream_reader, upstream_writer = await self._connect(host, port, target)
        try:
            path = (url.path or "/") + (f"?{url.query}" if url.query else "")
            forwarded = [("Host", url.netloc), *_end_to_end(headers, drop={"host"})]
            forwarded += (
                [("Connection", "Upgrade"), ("Upgrade", upgrade)] if upgrade else [("Connection", "close")]
            )
            upstream_writer.write(_head(f"{method} {path} HTTP/1.1", forwarded))
            await upstream_writer.drain()
            await _first_finished(
                self._relay_response(upstream_reader, writer, method, upgradable=bool(upgrade)),
                # Never finishes on its own: after the body it only watches for the browser hanging up.
                self._send_body(reader, upstream_writer, length, endless=bool(upgrade)),
            )
        finally:
            await _close(upstream_writer)

    async def _send_body(
        self, reader: asyncio.StreamReader, sink: asyncio.StreamWriter, length: int | None, *, endless: bool
    ) -> None:
        if endless:
            await self._copy(reader, sink)
            return
        if length is None:
            await _copy_chunked(reader, sink)
        else:
            await _copy_exactly(reader, sink, length)
        while await reader.read(_PIECE):  # nothing more belongs to this request, so it goes nowhere
            pass

    async def _relay_response(
        self, source: asyncio.StreamReader, writer: asyncio.StreamWriter, method: str, *, upgradable: bool
    ) -> None:
        length: int | None = None  # until the server closes, or the browser has read the last chunk
        while True:
            try:
                status_line, headers = await _read_head(source, strict=False)
            except _Refused as exc:
                raise _Refused(502, "The server sent an unreadable response") from exc
            head = _head(status_line, headers)
            self._count(len(head))
            version, _, rest = status_line.partition(" ")
            status = rest[:3]
            if not version.startswith("HTTP/1.") or not (status.isascii() and status.isdigit()):
                raise _Refused(502, "The server sent an unreadable response")
            if status == "101" and upgradable:
                writer.write(head)
                break
            if status == "101":
                raise _Refused(502, "The server changed protocols without being asked")
            if status[0] == "1":  # early hints and the like, the real response follows
                writer.write(head)
                continue
            writer.write(_head(status_line, [*_end_to_end(headers), ("Connection", "close")]))
            if method == "HEAD" or status in ("204", "304"):
                length = 0
            else:
                with contextlib.suppress(_Refused):  # an odd length is for the browser to judge
                    declared = any(name.lower() == "content-length" for name, _ in headers)
                    length = _body_length(headers) if declared else None
            break
        await writer.drain()
        if length is None:
            await self._copy(source, writer, received=True)
        else:
            await _copy_exactly(source, writer, length, self._count)


# --------------------------------------------------------------------------- HTTP/1.1 plumbing


async def _read_head(reader: asyncio.StreamReader, *, strict: bool) -> tuple[str, Headers]:
    """Start line and headers. Bad lines are refused in a request, where servers could read them differently from this proxy,
    and left out of a response, as browsers do."""
    try:
        raw = await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError as exc:
        raise _Refused(431, "The headers are too long") from exc
    start_line, *lines = raw[:-4].decode("latin-1").split("\r\n")
    if not _printable(start_line):
        raise _Refused(400, "Bad first line")
    headers: Headers = []
    for line in lines:
        name, separator, value = line.partition(":")
        if separator and name and name == name.strip() and _printable(line):
            headers.append((name, value.strip()))
        elif strict:
            raise _Refused(400, "Bad header")
    return start_line, headers


def _printable(line: str) -> bool:
    return not any((c < " " and c != "\t") or c == "\x7f" for c in line)


def _head(start_line: str, headers: Headers) -> bytes:
    lines = [start_line, *(f"{name}: {value}" for name, value in headers)]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


def _end_to_end(headers: Headers, drop: set[str] | frozenset[str] = frozenset()) -> Headers:
    named = {
        token.strip().lower()
        for name, value in headers
        if name.lower() == "connection"
        for token in value.split(",")
    }
    # A sender may not list framing headers as hop-by-hop, that would change where the body ends.
    unwanted = _HOP_BY_HOP | drop | (named - {"content-length", "transfer-encoding", "host"})
    return [(name, value) for name, value in headers if name.lower() not in unwanted]


def _body_length(headers: Headers) -> int | None:
    """Length of a request body, or None when it is chunked. Anything ambiguous is refused (request smuggling)."""
    lengths = {value for name, value in headers if name.lower() == "content-length"}
    codings = [value.lower() for name, value in headers if name.lower() == "transfer-encoding"]
    if codings:
        if lengths or codings != ["chunked"]:
            raise _Refused(400, "Ambiguous body length")
        return None
    if not lengths:
        return 0
    value = lengths.pop()
    if lengths or not (value.isascii() and value.isdigit()) or len(value) > 15:
        raise _Refused(400, "Bad content length")
    return int(value)


async def _copy_exactly(
    reader: asyncio.StreamReader,
    sink: asyncio.StreamWriter,
    length: int,
    count: Callable[[int], None] | None = None,
) -> None:
    while length > 0:
        data = await reader.read(min(length, _PIECE))
        if not data:
            raise EOFError
        length -= len(data)
        if count is not None:
            count(len(data))
        sink.write(data)
        await sink.drain()


async def _copy_chunked(reader: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
    while True:
        line = await reader.readuntil(b"\r\n")
        size_text = line[:-2].partition(b";")[0].strip()
        if not size_text or len(size_text) > 12 or size_text.strip(b"0123456789abcdefABCDEF"):
            raise EOFError
        size = int(size_text, 16)
        sink.write(b"%x\r\n" % size)
        if size == 0:
            break
        await _copy_exactly(reader, sink, size + 2)
    while (await reader.readuntil(b"\r\n")) != b"\r\n":  # trailers are optional information, and dropped
        pass
    sink.write(b"\r\n")
    await sink.drain()


async def _reply(writer: asyncio.StreamWriter, refused: _Refused) -> None:
    body = f"Omniscrape guard: {refused.reason}\n".encode("utf-8", "replace")
    head = _head(
        f"HTTP/1.1 {refused.status} Refused",
        [
            ("Content-Type", "text/plain; charset=utf-8"),
            ("Content-Length", str(len(body))),
            ("Connection", "close"),
        ],
    )
    with contextlib.suppress(OSError):
        writer.write(head + body)
        await writer.drain()


async def _first_finished(*work: Coroutine[Any, Any, None]) -> None:
    """Run all, stop when one ends, and leave nothing running. Raises what the first one raised."""
    tasks = [asyncio.create_task(coroutine) for coroutine in work]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    for task in done:
        task.result()


async def _close(writer: asyncio.StreamWriter) -> None:
    """Flush what is left for a moment, then make sure the socket is gone."""
    writer.close()
    try:
        async with asyncio.timeout(2):
            await writer.wait_closed()
    except (OSError, TimeoutError):
        pass
    finally:
        writer.transport.abort()
