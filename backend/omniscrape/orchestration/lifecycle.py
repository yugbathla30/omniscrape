"""What happens to a bot when its process ends badly."""

from __future__ import annotations

import uuid

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.config import get_settings
from omniscrape.db.base import utcnow
from omniscrape.db.models import Bot, ScrapingJob
from omniscrape.enums import LIVE_BOT_STATUSES, BotStatus, DesiredState
from omniscrape.orchestration.events import log_event, publish
from omniscrape.orchestration.frontier import release_bot_leases
from omniscrape.orchestration.redis import get_redis
from omniscrape.orchestration.views import bots_out


async def handle_crash(
    session: AsyncSession,
    bot_id: uuid.UUID,
    run_token: uuid.UUID | None,
    reason: str,
    *,
    restartable: bool = True,
) -> bool:
    """Give the bot's leases back, then queue it again or, after too many crashes, fail it. True when it will run again.

    Guarded by run_token, so the supervisor and the scheduler can both notice the same crash and only one acts.
    """
    settings, redis = get_settings(), get_redis()
    bot = await session.scalar(
        update(Bot)
        .where(Bot.id == bot_id, Bot.run_token == run_token, Bot.status.in_(LIVE_BOT_STATUSES))
        .values(run_token=None, worker_id=None, cpu_percent=0.0, memory_mb=0.0, restarts=Bot.restarts + 1)
        .returning(Bot),
        execution_options={"synchronize_session": False, "populate_existing": True},
    )
    if bot is None:
        return False
    await release_bot_leases(session, bot_id, count_attempt=True)
    again = restartable and bot.restarts <= settings.bot_max_restarts
    if bot.desired_state == DesiredState.STOP:
        bot.status, bot.finished_at, again = BotStatus.STOPPED, utcnow(), False
    elif bot.desired_state == DesiredState.PAUSE:
        bot.status = BotStatus.PAUSED
    elif again:
        bot.status = BotStatus.IDLE  # the scheduler queues it when it has work
        bot.current_task = "Restarting"
    else:
        bot.status, bot.finished_at, bot.error = BotStatus.FAILED, utcnow(), reason
    job = await session.get_one(ScrapingJob, bot.job_id)
    if bot.status != BotStatus.STOPPED:
        message = f"{bot.name} crashed: {reason}. " + (
            f"Restarting, attempt {bot.restarts} of {settings.bot_max_restarts}"
            if again
            else "It will not be restarted"
        )
        await log_event(
            session,
            redis,
            owner_id=job.owner_id,
            job_id=job.id,
            bot_id=bot.id,
            event="bot.crashed",
            level="error",
            message=message,
        )
    else:
        await session.commit()
    await publish(redis, job.owner_id, "bot.updated", job.id, (await bots_out(session, [bot]))[0])
    return again
