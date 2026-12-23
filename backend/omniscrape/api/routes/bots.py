from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.api.deps import CurrentUser, PagingDep, SessionDep, clean_name, get_bot, get_owned, paged
from omniscrape.db.models import Bot, BotMetric, ScrapingJob, User
from omniscrape.enums import FINAL_BOT_STATUSES, BotStatus
from omniscrape.orchestration import service
from omniscrape.orchestration.events import log_event, publish
from omniscrape.orchestration.redis import get_redis
from omniscrape.schemas import BotOut, BotPatch, BotTypeInfo, MetricOut, Page
from omniscrape.security.audit import record_audit

router = APIRouter(tags=["bots"])

METRIC_ROWS = 200


@router.get("/bot-types")
async def bot_types(user: CurrentUser) -> list[BotTypeInfo]:
    return service.bot_types()


@router.get("/bots")
async def list_bots(
    user: CurrentUser,
    session: SessionDep,
    paging: PagingDep,
    active: bool | None = None,
    status: Annotated[list[BotStatus] | None, Query()] = None,
    bot_type: Annotated[str | None, Query(max_length=40)] = None,
    job_id: uuid.UUID | None = None,
) -> Page[BotOut]:
    """`active=true` means every bot that has not finished, including ones that wait or are paused."""
    statement = (
        select(Bot).join(ScrapingJob, ScrapingJob.id == Bot.job_id).where(ScrapingJob.owner_id == user.id)
    )
    if job_id:
        await get_owned(session, ScrapingJob, job_id, user)
        statement = statement.where(Bot.job_id == job_id)
    if active is not None:
        statement = statement.where(
            Bot.status.not_in(FINAL_BOT_STATUSES) if active else Bot.status.in_(FINAL_BOT_STATUSES)
        )
    if status:
        statement = statement.where(Bot.status.in_(status))
    if bot_type:
        statement = statement.where(Bot.bot_type == bot_type)
    rows, total = await paged(
        session, statement.order_by(ScrapingJob.created_at.desc(), Bot.created_at, Bot.id), paging
    )
    return Page(items=await service.bots_out(session, [row[0] for row in rows]), total=total)


async def _view(session: AsyncSession, bot: Bot) -> BotOut:
    return (await service.bots_out(session, [bot]))[0]


async def _announce(session: AsyncSession, user: User, bot: Bot) -> BotOut:
    view = await _view(session, bot)
    await publish(get_redis(), user.id, "bot.updated", bot.job_id, view)
    return view


@router.get("/bots/{bot_id}")
async def get_one_bot(bot_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> BotOut:
    return await _view(session, await get_bot(session, bot_id, user))


@router.patch("/bots/{bot_id}")
async def rename_bot(
    bot_id: uuid.UUID, payload: BotPatch, request: Request, user: CurrentUser, session: SessionDep
) -> BotOut:
    bot = await get_bot(session, bot_id, user)
    before, bot.name = bot.name, clean_name(payload.name)
    record_audit(session, user, "bot.renamed", "bot", bot.id, {"from": before, "to": bot.name}, request)
    await session.commit()
    return await _announce(session, user, bot)


@router.get("/bots/{bot_id}/metrics")
async def bot_metrics(bot_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> list[MetricOut]:
    bot = await get_bot(session, bot_id, user)
    rows = (
        await session.scalars(
            select(BotMetric)
            .where(BotMetric.bot_id == bot.id)
            .order_by(BotMetric.sampled_at.desc())
            .limit(METRIC_ROWS)
        )
    ).all()
    return [MetricOut.model_validate(row) for row in reversed(rows)]


async def _change_state(
    bot_id: uuid.UUID, action: service.Action, request: Request, user: User, session: AsyncSession
) -> BotOut:
    bot = await get_bot(session, bot_id, user, lock=True)
    try:
        await service.set_bot_state(session, bot, action)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    done = {"pause": "paused", "resume": "resumed", "stop": "stopped"}[action]
    record_audit(
        session, user, f"bot.{done}", "bot", bot.id, {"name": bot.name, "job_id": str(bot.job_id)}, request
    )
    # Commits the change together with the log line.
    await log_event(
        session,
        get_redis(),
        owner_id=user.id,
        job_id=bot.job_id,
        bot_id=bot.id,
        event=f"bot.{action}_requested",
        message=f"You asked to {action} {bot.name}",
    )
    return await _announce(session, user, bot)


@router.post("/bots/{bot_id}/pause")
async def pause_bot(bot_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep) -> BotOut:
    return await _change_state(bot_id, "pause", request, user, session)


@router.post("/bots/{bot_id}/resume")
async def resume_bot(bot_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep) -> BotOut:
    return await _change_state(bot_id, "resume", request, user, session)


@router.post("/bots/{bot_id}/stop")
async def stop_bot(bot_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep) -> BotOut:
    return await _change_state(bot_id, "stop", request, user, session)
