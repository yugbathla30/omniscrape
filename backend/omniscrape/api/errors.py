"""Turning known failures into short JSON answers: {"detail": ...}."""

from __future__ import annotations

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy.exc import DataError, IntegrityError, InterfaceError, OperationalError

log = structlog.get_logger()


async def _validation(request: Request, exc: Exception) -> JSONResponse:
    # FastAPI also echoes the rejected input, which can be a password or a token.
    assert isinstance(exc, RequestValidationError)
    errors = [
        {"type": error["type"], "loc": list(error["loc"]), "msg": error["msg"].removeprefix("Value error, ")}
        for error in exc.errors()
    ]
    return JSONResponse({"detail": errors}, status_code=422)


async def _unstorable(request: Request, exc: Exception) -> JSONResponse:
    """The database refused a value that looked fine, such as text with a NUL character."""
    log.warning("value refused by the database", error=str(getattr(exc, "orig", exc)))
    return JSONResponse(
        {
            "detail": [
                {
                    "type": "value_error",
                    "loc": ["request"],
                    "msg": "A value contains characters that can't be stored, or is too large.",
                }
            ]
        },
        status_code=422,
    )


async def _conflict(request: Request, exc: Exception) -> JSONResponse:
    log.warning("write conflict", error=str(getattr(exc, "orig", exc)))
    return JSONResponse(
        {"detail": "Something this depends on was just changed or deleted. Reload the page and try again."},
        status_code=409,
    )


async def _unavailable(request: Request, exc: Exception) -> JSONResponse:
    log.error("service unavailable", error=str(exc))
    service = "Redis" if isinstance(exc, RedisError) else "The database"
    return JSONResponse(
        {"detail": f"{service} can't be reached right now. Try again in a moment."},
        status_code=503,
        headers={"Retry-After": "5"},
    )


def add_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, _validation)
    app.add_exception_handler(DataError, _unstorable)
    app.add_exception_handler(IntegrityError, _conflict)
    for kind in (RedisError, OperationalError, InterfaceError):
        app.add_exception_handler(kind, _unavailable)
