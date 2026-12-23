"""Applied to every request: an id, a log line, security headers, readable 500s and the cross-site check."""

from __future__ import annotations

import re
import time
import uuid

import structlog
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from omniscrape.api.deps import SESSION_COOKIE, bearer_token
from omniscrape.api.origins import origin_allowed

log = structlog.get_logger()

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_REQUEST_ID = re.compile(r"[A-Za-z0-9._\-]{1,64}")
# Inline styles are needed by the chart and popover libraries. Scripts only ever come from our own files.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


class RequestContextMiddleware:
    """Outermost: request id, security headers and one log line per request."""

    def __init__(self, app: ASGIApp, *, https: bool):
        self.app = app
        self.headers = {
            "Content-Security-Policy": CONTENT_SECURITY_POLICY,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "same-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
            "Cross-Origin-Opener-Policy": "same-origin",
        }
        if https:
            self.headers["Strict-Transport-Security"] = "max-age=31536000"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        given = HTTPConnection(scope).headers.get("x-request-id", "")
        request_id = given if _REQUEST_ID.fullmatch(given) else uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        status, started = 500, time.perf_counter()

        async def send_with_headers(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                for name, value in self.headers.items():
                    headers.setdefault(name, value)
                headers["X-Request-ID"] = request_id
                if scope["path"].startswith("/api/"):
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        with structlog.contextvars.bound_contextvars(request_id=request_id):
            try:
                await self.app(scope, receive, send_with_headers)
            finally:
                if scope["path"] != "/health":
                    log.info(
                        "request",
                        method=scope["method"],
                        path=scope["path"],
                        status=status,
                        ms=round((time.perf_counter() - started) * 1000, 1),
                    )


class UnexpectedErrorMiddleware:
    """Answer an unhandled exception with JSON. Sits inside CORS, so the browser can read the answer too."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def watch(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, receive, watch)
        except Exception:
            log.exception("unhandled error", method=scope["method"], path=scope["path"])
            if started:
                raise  # too late for a proper answer; the server closes the connection
            message = f"Something went wrong on the server. Try again. If it keeps happening, look for request {scope['state']['request_id']} in the server log."
            await JSONResponse({"detail": message}, status_code=500)(scope, receive, send)


class BodyLimitMiddleware:
    """Refuse a request body over the limit, whether or not its length was declared."""

    def __init__(self, app: ASGIApp, *, limit: int):
        self.app = app
        self.limit = limit
        self.message = f"The request is too large. The limit is {limit // 1_048_576} MB."

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = HTTPConnection(scope).headers.get("content-length", "")
        if declared.isdecimal() and int(declared) > self.limit:
            return await JSONResponse({"detail": self.message}, status_code=413)(scope, receive, send)
        size = 0

        async def counted() -> Message:
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > self.limit:
                raise HTTPException(413, self.message)  # FastAPI is reading the body and answers with this
            return message

        await self.app(scope, counted, send)


class OriginMiddleware:
    """Stops other websites from acting for a signed-in browser.

    Requests with a bearer token pass: a website can't make a browser add one. Everything else that changes something needs
    an allowed Origin. Without a session cookie a missing Origin is fine too, so command-line clients can sign in.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in SAFE_METHODS:
            connection = HTTPConnection(scope)
            exempt = bearer_token(connection) is not None or (
                "origin" not in connection.headers and SESSION_COOKIE not in connection.cookies
            )
            if not exempt and not origin_allowed(connection.headers):
                detail = "This request came from a site that isn't allowed. Open the dashboard at its own address, or add this one to OMNI_CORS_ORIGINS."
                return await JSONResponse({"detail": detail}, status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)
