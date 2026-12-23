from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import or_, select

from omniscrape.api.deps import CurrentUser, PagingDep, SessionDep, paged
from omniscrape.db.models import AuditLog
from omniscrape.enums import UserRole
from omniscrape.schemas import AuditOut, Page

router = APIRouter(tags=["audit"])


@router.get("/audit-logs")
async def list_audit_logs(
    user: CurrentUser,
    session: SessionDep,
    paging: PagingDep,
    action: Annotated[str | None, Query(max_length=60)] = None,
) -> Page[AuditOut]:
    """`action` is one action ("job.created") or everything about one thing ("job")."""
    statement = select(AuditLog)
    if user.role != UserRole.ADMIN:
        statement = statement.where(AuditLog.user_id == user.id)
    if action:
        statement = statement.where(
            or_(AuditLog.action == action, AuditLog.action.startswith(f"{action}.", autoescape=True))
        )
    rows, total = await paged(session, statement.order_by(AuditLog.created_at.desc(), AuditLog.id), paging)
    return Page(items=[AuditOut.model_validate(row[0]) for row in rows], total=total)
