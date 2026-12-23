"""HTTPX transport that only connects to addresses the SSRF guard has verified."""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterable, AsyncIterator, Iterable
from functools import lru_cache
from typing import Any

import certifi
import httpcore
import httpx

from omniscrape.net.ssrf import SsrfGuard


@lru_cache(maxsize=1)
def tls_context() -> ssl.SSLContext:
    """Certifi's roots plus the operating system's, so an operator can add a private CA. Loading them takes a while."""
    context = ssl.create_default_context(cafile=certifi.where())
    context.load_default_certs()
    return context


class PinnedBackend(httpcore.AsyncNetworkBackend):
    """Resolves and checks the host, then connects to that very address.

    httpcore asks for a connection by host name and does TLS afterwards with the original name, so certificates are still
    verified against the site and not the address.
    """

    def __init__(self, guard: SsrfGuard):
        self._guard = guard
        self._backend = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        failure: Exception = httpcore.ConnectError(f"No address of {host} could be reached")
        try:
            async with asyncio.timeout(timeout):
                addresses = await self._guard.resolve(host, port)
                for i, address in enumerate(addresses):
                    # Share the time out, so one dead address doesn't use up what the next ones need.
                    share = None if timeout is None else timeout / (len(addresses) - i)
                    try:
                        return await self._backend.connect_tcp(
                            address, port, share, local_address, socket_options
                        )
                    except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                        failure = exc
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout(f"Connecting to {host} timed out") from exc
        raise failure

    async def connect_unix_socket(self, path: str, *args: Any, **kwargs: Any) -> httpcore.AsyncNetworkStream:
        raise httpcore.UnsupportedProtocol("Unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream: AsyncIterable[bytes]):
        self._stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for part in self._stream:
            yield part

    async def aclose(self) -> None:
        if hasattr(self._stream, "aclose"):
            await self._stream.aclose()


class PinnedTransport(httpx.AsyncBaseTransport):
    """httpx.AsyncHTTPTransport has no way to pass a network backend, so this wraps the connection pool directly.

    Failures surface as httpcore exceptions, which SafeFetcher classifies.
    """

    def __init__(self, guard: SsrfGuard, *, max_connections: int = 64, max_keepalive: int = 16):
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=tls_context(),
            max_connections=max_connections,
            max_keepalive_connections=max_keepalive,
            keepalive_expiry=15.0,
            network_backend=PinnedBackend(guard),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = httpcore.URL(
            scheme=request.url.raw_scheme,
            host=request.url.raw_host,
            port=request.url.port,
            target=request.url.raw_path,
        )
        core_request = httpcore.Request(
            method=request.method,
            url=url,
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        response = await self._pool.handle_async_request(core_request)
        return httpx.Response(
            status_code=response.status,
            headers=response.headers,
            stream=_ResponseStream(response.stream),  # type: ignore[arg-type]
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()
