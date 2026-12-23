from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.api.deps import SESSION_COOKIE, OptionalIdentity, SessionDep, revoke
from omniscrape.api.throttle import LoginAttempt
from omniscrape.config import get_settings
from omniscrape.db.base import utcnow
from omniscrape.db.models import User
from omniscrape.enums import UserRole
from omniscrape.schemas import AuthStatus, LoginIn, RegisterIn, TokenOut, UserOut
from omniscrape.security.audit import record_audit
from omniscrape.security.passwords import hash_password, needs_rehash, verify_password
from omniscrape.security.tokens import issue_token

router = APIRouter(prefix="/auth", tags=["auth"])

REGISTRATION_LOCK = 0x6F6D6E69  # "omni", for pg_advisory_xact_lock


def _sign_in(response: Response, user: User) -> None:
    token, lifetime = issue_token(user)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=lifetime,
        path="/",
        httponly=True,
        samesite="lax",
        secure=get_settings().cookie_secure,
    )


async def _no_accounts(session: AsyncSession) -> bool:
    return not await session.scalar(select(exists().where(User.id.is_not(None))))


@router.get("/status")
async def status(session: SessionDep, identity: OptionalIdentity) -> AuthStatus:
    first = await _no_accounts(session)
    return AuthStatus(
        setup_required=first,
        registration_open=first or get_settings().allow_registration,
        user=UserOut.model_validate(identity[0]) if identity else None,
    )


@router.post("/register", status_code=201)
async def register(payload: RegisterIn, request: Request, response: Response, session: SessionDep) -> UserOut:
    """Create an account and sign in. The first one becomes the administrator."""
    closed = HTTPException(
        403,
        "This server already has an account, so registration is closed. Sign in, or ask its administrator to add you.",
    )
    if not get_settings().allow_registration and not await _no_accounts(session):
        raise closed
    await LoginAttempt(request, "register").begin()
    password_hash = await hash_password(payload.password.get_secret_value())
    # Two people opening a new installation at the same moment must not both become the administrator.
    await session.execute(select(func.pg_advisory_xact_lock(REGISTRATION_LOCK)))
    first = await _no_accounts(session)
    if not first and not get_settings().allow_registration:
        raise closed
    email = payload.email.strip().lower()
    if await session.scalar(select(exists().where(User.email == email))):
        raise HTTPException(409, "An account with this email already exists. Sign in instead.")
    user = User(
        email=email,
        password_hash=password_hash,
        display_name=payload.display_name.strip() or email.split("@")[0],
        role=UserRole.ADMIN if first else UserRole.MEMBER,
        last_login_at=utcnow(),
    )
    session.add(user)
    await session.flush()
    record_audit(session, user, "auth.registered", "user", user.id, {"role": user.role}, request)
    await session.commit()
    _sign_in(response, user)
    return UserOut.model_validate(user)


async def _check_login(payload: LoginIn, request: Request, session: SessionDep) -> User:
    """The same answer and the same work whether the email or the password is wrong."""
    email = payload.email.strip().lower()
    attempt = LoginAttempt(request, email)
    await attempt.begin()
    user = await session.scalar(select(User).where(User.email == email))
    password = payload.password.get_secret_value()
    correct = await verify_password(user.password_hash if user else None, password)
    if user is None or not correct or not user.is_active:
        record_audit(
            session, user, "auth.login_failed", "user", user.id if user else "", {"email": email}, request
        )
        await session.commit()
        raise HTTPException(401, "The email or password is wrong.")
    await attempt.succeeded()
    if needs_rehash(user.password_hash):
        user.password_hash = await hash_password(password)
    user.last_login_at = utcnow()
    return user


CheckedUser = Annotated[User, Depends(_check_login)]


@router.post("/login")
async def login(user: CheckedUser, request: Request, response: Response, session: SessionDep) -> UserOut:
    record_audit(session, user, "auth.login", "user", user.id, None, request)
    await session.commit()
    _sign_in(response, user)
    return UserOut.model_validate(user)


@router.post("/token")
async def token(user: CheckedUser, request: Request, session: SessionDep) -> TokenOut:
    """For API clients: send the result as `Authorization: Bearer <token>`."""
    record_audit(session, user, "auth.token_created", "user", user.id, None, request)
    await session.commit()
    value, lifetime = issue_token(user)
    return TokenOut(access_token=value, expires_in=lifetime)


@router.post("/logout", status_code=204)
async def logout(
    request: Request, response: Response, session: SessionDep, identity: OptionalIdentity
) -> None:
    """Ends this session. Also fine when there is none."""
    response.delete_cookie(
        SESSION_COOKIE, path="/", httponly=True, samesite="lax", secure=get_settings().cookie_secure
    )
    if identity:
        user, session_token = identity
        await revoke(session_token)
        record_audit(session, user, "auth.logout", "user", user.id, None, request)
        await session.commit()
