"""The ASGI application: `uvicorn omniscrape.api.app:app`."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import text

from omniscrape import __version__
from omniscrape.api.errors import add_error_handlers
from omniscrape.api.live import LiveHub
from omniscrape.api.middleware import (
    BodyLimitMiddleware,
    OriginMiddleware,
    RequestContextMiddleware,
    UnexpectedErrorMiddleware,
)
from omniscrape.api.origins import configured_origins
from omniscrape.api.routes import (
    audit,
    auth,
    bots,
    credentials,
    exports,
    inspect,
    jobs,
    overview,
    projects,
    records,
    schemas,
    sources,
    system,
    ws,
)
from omniscrape.api.static import Dashboard, find_frontend
from omniscrape.config import get_settings
from omniscrape.db.session import dispose_engine, get_engine
from omniscrape.logging import configure_logging
from omniscrape.orchestration.redis import close_redis, get_redis

log = structlog.get_logger()

MAX_BODY_BYTES = 4 * 1024 * 1024  # an export of 50,000 chosen records is about 2 MB of ids
SWAGGER = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/"


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging("api")
    log.info("api started", version=__version__, environment=get_settings().environment)
    yield
    await app.state.live.close()
    await close_redis()
    await dispose_engine()


def create_app(frontend: Path | None = None) -> FastAPI:
    """Build the application. `frontend` is a folder with a built dashboard; by default it is looked up."""
    settings = get_settings()
    app = FastAPI(
        title="Omniscrape",
        version=__version__,
        description="Sign in with `POST /api/v1/auth/token` and send the token as `Authorization: Bearer <token>`.",
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=_lifespan,
    )
    app.state.live = LiveHub()
    add_error_handlers(app)

    # The last one added is the outermost.
    app.add_middleware(UnexpectedErrorMiddleware)
    app.add_middleware(BodyLimitMiddleware, limit=MAX_BODY_BYTES)
    app.add_middleware(OriginMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=configured_origins(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["Content-Disposition", "X-Request-ID"],
        max_age=600,
    )
    app.add_middleware(RequestContextMiddleware, https=settings.cookie_secure)

    v1 = APIRouter(prefix="/api/v1")
    for module in (
        auth,
        overview,
        projects,
        schemas,
        credentials,
        sources,
        inspect,
        jobs,
        bots,
        records,
        exports,
        system,
        audit,
        ws,
    ):
        v1.include_router(module.router)
    app.include_router(v1)
    app.add_api_route("/health", _health, include_in_schema=False)
    app.add_api_route("/api/docs", _docs(app), include_in_schema=False)
    if folder := frontend or find_frontend():
        app.mount("/", Dashboard(directory=folder), name="dashboard")
    return app


async def _reachable(check: Awaitable[object]) -> bool:
    try:
        async with asyncio.timeout(3):
            await check
        return True
    except Exception as exc:
        log.warning("health check failed", error=f"{type(exc).__name__}: {exc}")
        return False


async def _ping_database() -> None:
    async with get_engine().connect() as connection:
        await connection.execute(text("select 1"))


async def _health() -> JSONResponse:
    database, redis = await asyncio.gather(_reachable(_ping_database()), _reachable(get_redis().ping()))
    healthy = database and redis
    body = {
        "status": "ok" if healthy else "unavailable",
        "database": "ok" if database else "unavailable",
        "redis": "ok" if redis else "unavailable",
    }
    return JSONResponse(body, status_code=200 if healthy else 503, headers={"Cache-Control": "no-store"})


def _docs(app: FastAPI) -> Callable[[], Awaitable[HTMLResponse]]:
    """Swagger UI from its CDN, with a policy that allows exactly those files and its one inline script."""
    page = get_swagger_ui_html(
        openapi_url=app.openapi_url or "",
        title="Omniscrape API",
        swagger_js_url=f"{SWAGGER}swagger-ui-bundle.js",
        swagger_css_url=f"{SWAGGER}swagger-ui.css",
        swagger_favicon_url="data:,",
    )
    html = bytes(page.body).decode()
    hashes = [
        base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        for script in re.findall(r"<script>(.*?)</script>", html, re.S)
    ]
    scripts = " ".join([SWAGGER, *(f"'sha256-{value}'" for value in hashes)])
    policy = (
        f"default-src 'none'; script-src {scripts}; style-src {SWAGGER} 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )

    async def docs() -> HTMLResponse:
        return HTMLResponse(html, headers={"Content-Security-Policy": policy})

    return docs


app = create_app()
