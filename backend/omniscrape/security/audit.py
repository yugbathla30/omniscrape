"""Who did what, and from where. Never put secrets in `detail`."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from omniscrape.db.models import AuditLog, User


def client_ip(connection: HTTPConnection | None) -> str | None:
    """The peer address. Behind a proxy, run uvicorn with --proxy-headers and --forwarded-allow-ips so this is the real client."""
    return connection.client.host[:64] if connection is not None and connection.client else None


def record_audit(
    session: AsyncSession,
    user: User | None,
    action: str,
    entity_type: str = "",
    entity_id: uuid.UUID | str = "",
    detail: dict[str, Any] | None = None,
    request: HTTPConnection | None = None,
) -> None:
    """Add an entry to the caller's transaction, so it is stored exactly when the action itself is."""
    session.add(
        AuditLog(
            user_id=user.id if user else None,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id),
            detail=detail or {},
            ip_address=client_ip(request),
        )
    )
