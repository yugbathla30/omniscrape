from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.config import get_settings
from omniscrape.db.base import utcnow
from omniscrape.db.models import WorkerNode
from omniscrape.schemas import WorkerOut

FORGET_AFTER = timedelta(hours=1)


async def list_workers(session: AsyncSession) -> list[WorkerOut]:
    """Workers seen in the last hour. One that stopped reporting shows as unhealthy before it disappears."""
    now, silence = utcnow(), timedelta(seconds=get_settings().bot_stale_seconds)
    rows = await session.scalars(
        select(WorkerNode)
        .where(WorkerNode.heartbeat_at > now - FORGET_AFTER)
        .order_by(WorkerNode.started_at, WorkerNode.id)
    )
    return [
        WorkerOut.model_validate(row).model_copy(update={"healthy": now - row.heartbeat_at < silence})
        for row in rows
    ]
