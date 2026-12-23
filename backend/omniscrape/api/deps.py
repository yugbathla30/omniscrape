"""What routes share: the database session, who is asking, paging, and "is this theirs"."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from sqlalchemy import Select, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from omniscrape.db.models import (
    Bot,
    Credential,
    ExportJob,
    ExtractionSchema,
    ScrapingJob,
    ScrapingProject,
    User,
)
from omniscrape.db.session import session_factory
from omniscrape.enums import UserRole
from omniscrape.orchestration.redis import get_redis
from omniscrape.security.tokens import SessionToken, read_token

SESSION_COOKIE = "omni_session"
NAMES: dict[type[Any], str] = {
    ScrapingProject: "Project",
    ExtractionSchema: "Schema",
    Credential: "Credential",
    ScrapingJob: "Job",
    ExportJob: "Export",
}


async def get_session() -> AsyncIterator[AsyncSession]:
    """One session per request. Routes commit; anything uncommitted is rolled back."""
    async with session_factory()() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]


# ---------------------------------------------------------------- who is asking


def bearer_token(connection: HTTPConnection) -> str | None:
    """The token of an API client. When there is one, the cookie is ignored, so cross-site rules don't apply."""
    scheme, _, token = connection.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else None


def _revoked_key(token: SessionToken) -> str:
    return f"omni:signed-out:{token.token_id}"


async def revoke(token: SessionToken) -> None:
    """Signing out ends the token itself, not just the browser's copy of it."""
    if token.seconds_left:
        await get_redis().set(_revoked_key(token), 1, ex=token.seconds_left)


async def authenticate(session: AsyncSession, raw: str | None) -> tuple[User, SessionToken] | None:
    token = read_token(raw) if raw else None
    if token is None or await get_redis().exists(_revoked_key(token)):
        return None
    user = await session.scalar(
        select(User).where(User.id == token.user_id, User.is_active, User.token_version == token.version)
    )
    return (user, token) if user else None


async def current_identity(request: Request, session: SessionDep) -> tuple[User, SessionToken] | None:
    bearer = bearer_token(request)
    return await authenticate(session, request.cookies.get(SESSION_COOKIE) if bearer is None else bearer)


OptionalIdentity = Annotated[tuple[User, SessionToken] | None, Depends(current_identity)]


async def current_user(identity: OptionalIdentity) -> User:
    if identity is None:
        raise HTTPException(401, "Sign in to continue.", headers={"WWW-Authenticate": "Bearer"})
    return identity[0]


CurrentUser = Annotated[User, Depends(current_user)]


async def current_admin(user: CurrentUser) -> User:
    if user.role != UserRole.ADMIN:
        raise HTTPException(403, "Only an administrator can do this.")
    return user


AdminUser = Annotated[User, Depends(current_admin)]


# ---------------------------------------------------------------- lists


@dataclass(slots=True)
class Paging:
    limit: Annotated[int, Query(ge=1, le=500)] = 50
    offset: Annotated[int, Query(ge=0, le=100_000_000)] = 0


PagingDep = Annotated[Paging, Depends()]
SearchQuery = Annotated[str, Query(max_length=300)]


async def paged(
    session: AsyncSession, statement: Select[*tuple[Any, ...]], paging: Paging
) -> tuple[Sequence[Any], int]:
    """One page of rows and how many there are in all."""
    total = await session.scalar(select(func.count()).select_from(statement.order_by(None).subquery())) or 0
    rows = (
        (await session.execute(statement.limit(paging.limit).offset(paging.offset))).all()
        if total > paging.offset
        else []
    )
    return rows, total


# ---------------------------------------------------------------- ownership. Someone else's id looks exactly like a missing one


async def get_owned[T](
    session: AsyncSession, model: type[T], id: uuid.UUID, user: User, *, lock: bool = False
) -> T:
    statement = select(model).where(model.id == id, model.owner_id == user.id)  # type: ignore[attr-defined]
    row = await session.scalar(statement.with_for_update() if lock else statement)
    if row is None:
        raise HTTPException(404, f"{NAMES[model]} not found.")
    return row


async def get_bot(session: AsyncSession, id: uuid.UUID, user: User, *, lock: bool = False) -> Bot:
    statement = (
        select(Bot)
        .join(ScrapingJob, ScrapingJob.id == Bot.job_id)
        .where(Bot.id == id, ScrapingJob.owner_id == user.id)
    )
    bot = await session.scalar(statement.with_for_update(of=Bot) if lock else statement)
    if bot is None:
        raise HTTPException(404, "Bot not found.")
    return bot


# ---------------------------------------------------------------- errors


def invalid(message: str, *where: str) -> RequestValidationError:
    """A 422 in the same shape as FastAPI's own, for rules that a type can't express."""
    return RequestValidationError([{"type": "value_error", "loc": where, "msg": message}])


def clean_name(value: str) -> str:
    """Trim a name, and refuse one that is only spaces."""
    if not (name := " ".join(value.split())):
        raise invalid("Enter a name.", "body", "name")
    return name


async def commit_unique(session: AsyncSession, message: str) -> None:
    """Commit, and turn a clash with a unique constraint into a 409 with a readable reason."""
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise HTTPException(409, message) from None
        raise
