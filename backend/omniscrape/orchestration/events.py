"""Live events for the dashboard, over Redis pub/sub. Losing one is harmless: the database has the truth."""

from __future__ import annotations

import uuid
from typing import Any

import orjson
import structlog
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.db.models import JobLog
from omniscrape.schemas import LogOut

log = structlog.get_logger()

CHANNEL_PREFIX = "omni:events:"


def channel_for(user_id: uuid.UUID | str) -> str:
    return f"{CHANNEL_PREFIX}{user_id}"


async def publish(
    redis: Redis,
    user_id: uuid.UUID | str,
    type: str,
    job_id: uuid.UUID | str | None,
    data: BaseModel | dict[str, Any],
) -> None:
    payload = data.model_dump(mode="json") if isinstance(data, BaseModel) else data
    try:
        await redis.publish(
            channel_for(user_id),
            orjson.dumps(
                {"type": type, "job_id": str(job_id) if job_id else None, "data": payload}, default=str
            ),
        )
    except (RedisError, OSError) as exc:
        log.warning("event not published", type=type, error=str(exc))


async def write_logs(session: AsyncSession, rows: list[dict[str, Any]]) -> list[LogOut]:
    """Insert log rows and return them with their sequence numbers, ready to publish after commit."""
    if not rows:
        return []
    result = await session.scalars(insert(JobLog).returning(JobLog, sort_by_parameter_order=True), rows)
    return [LogOut.model_validate(row) for row in result]


async def log_event(
    session: AsyncSession,
    redis: Redis,
    *,
    owner_id: uuid.UUID,
    job_id: uuid.UUID,
    event: str,
    message: str,
    level: str = "info",
    bot_id: uuid.UUID | None = None,
    **context: Any,
) -> None:
    """Write one log line, commit, publish. For the scheduler and API; bots batch theirs."""
    lines = await write_logs(
        session,
        [
            {
                "job_id": job_id,
                "bot_id": bot_id,
                "level": level,
                "event": event,
                "message": message,
                "context": context,
            }
        ],
    )
    await session.commit()
    for line in lines:
        await publish(redis, owner_id, "log", job_id, line)
