"""Signed session tokens. The same token works as the browser cookie and as an API bearer token."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

import jwt

from omniscrape.config import get_settings
from omniscrape.db.models import User
from omniscrape.security.keys import SESSION, derive_key

_ALGORITHM = "HS256"
_AUDIENCE = "omniscrape"


@dataclass(frozen=True, slots=True)
class SessionToken:
    user_id: uuid.UUID
    version: int  # must equal users.token_version
    token_id: str
    expires_at: int

    @property
    def seconds_left(self) -> int:
        return max(0, self.expires_at - int(time.time()))


def issue_token(user: User) -> tuple[str, int]:
    """Return the token and its lifetime in seconds."""
    lifetime = get_settings().session_ttl_hours * 3600
    now = int(time.time())
    claims = {
        "sub": str(user.id),
        "ver": user.token_version,
        "jti": uuid.uuid4().hex,
        "aud": _AUDIENCE,
        "iat": now,
        "exp": now + lifetime,
    }
    return jwt.encode(claims, derive_key(SESSION), algorithm=_ALGORITHM), lifetime


def read_token(token: str) -> SessionToken | None:
    """Check signature and expiry. None for anything that isn't a valid token of ours."""
    try:
        claims = jwt.decode(
            token,
            derive_key(SESSION),
            algorithms=[_ALGORITHM],
            audience=_AUDIENCE,
            options={"require": ["sub", "ver", "jti", "exp"]},
        )
        return SessionToken(
            uuid.UUID(claims["sub"]), int(claims["ver"]), str(claims["jti"]), int(claims["exp"])
        )
    except (jwt.InvalidTokenError, ValueError, TypeError):
        return None
