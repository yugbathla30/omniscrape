"""What the API asks of the orchestrator: create jobs and change what jobs and bots should be doing."""

from __future__ import annotations

import uuid
from typing import Literal
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.bots.registry import specs
from omniscrape.config import get_settings
from omniscrape.contracts import JobConfig, SchemaSpec
from omniscrape.db.base import utcnow
from omniscrape.db.models import Bot, Credential, ExtractionSchema, ScrapingJob, ScrapingProject, User
from omniscrape.enums import (
    FINAL_BOT_STATUSES,
    FINAL_JOB_STATUSES,
    LIVE_BOT_STATUSES,
    BotStatus,
    DesiredState,
    JobStatus,
)
from omniscrape.orchestration.broker import enqueue_bot, enqueue_export, enqueue_prepare
from omniscrape.orchestration.views import bots_out, job_out, queue_length
from omniscrape.planner.limits import settings_in
from omniscrape.schemas import BotTypeInfo, JobCreate

__all__ = [
    "bot_types",
    "bots_out",
    "create_job",
    "enqueue_bot",
    "enqueue_export",
    "enqueue_prepare",
    "job_out",
    "queue_length",
    "set_bot_state",
    "set_job_state",
]

DEFAULT_PROJECT = "My project"
Action = Literal["pause", "resume", "stop"]


def bot_types() -> list[BotTypeInfo]:
    return [
        BotTypeInfo(
            type=s.type,
            label=s.label,
            description=s.description,
            consumes=list(s.consumes),
            uses_network=s.uses_network,
        )
        for s in specs()
    ]  # type: ignore[arg-type]


def clamp_config(config: JobConfig) -> JobConfig:
    """Apply the server's ceilings. People can be gentler than these, never harsher."""
    settings = get_settings()
    return config.model_copy(
        update={
            "max_pages": min(config.max_pages, settings.max_pages_per_job),
            "max_depth": min(config.max_depth, settings.max_depth),
            "max_scrolls": min(config.max_scrolls, settings.max_scrolls),
            "max_concurrency": min(config.max_concurrency, settings.max_domain_concurrency),
            "crawl_delay_seconds": max(config.crawl_delay_seconds, settings.min_crawl_delay_seconds),
        }
    )


async def _project_for(session: AsyncSession, user: User, project_id: uuid.UUID | None) -> ScrapingProject:
    if project_id is not None:
        project = await session.scalar(
            select(ScrapingProject).where(
                ScrapingProject.id == project_id, ScrapingProject.owner_id == user.id
            )
        )
        if project is None:
            raise LookupError("Project not found")
        return project
    project = await session.scalar(
        select(ScrapingProject).where(
            ScrapingProject.owner_id == user.id, ScrapingProject.name == DEFAULT_PROJECT
        )
    )
    if project is None:
        project = ScrapingProject(owner_id=user.id, name=DEFAULT_PROJECT)
        session.add(project)
        await session.flush()
    return project


async def create_job(session: AsyncSession, user: User, payload: JobCreate) -> ScrapingJob:
    """Store a job. Raises LookupError when a referenced project, schema or credential is not the user's.

    The caller commits and then calls `enqueue_prepare(job.id)`.
    """
    project = await _project_for(session, user, payload.project_id)
    # "Crawl up to 500 pages and export as CSV" counts, unless the settings say something else.
    named = {
        key: value
        for key, value in settings_in(payload.instruction).items()
        if key not in payload.config.model_fields_set
    }
    config = clamp_config(JobConfig.model_validate({**payload.config.model_dump(), **named}))
    if payload.schema_id is not None:
        saved = await session.scalar(
            select(ExtractionSchema).where(
                ExtractionSchema.id == payload.schema_id, ExtractionSchema.owner_id == user.id
            )
        )
        if saved is None:
            raise LookupError("Schema not found")
        if config.extraction_schema is None:
            config = config.model_copy(
                update={"extraction_schema": SchemaSpec.model_validate(saved.definition)}
            )
    if config.credential_id:
        try:
            credential_id = uuid.UUID(config.credential_id)
        except ValueError:
            raise LookupError("Credential not found") from None
        if not await session.scalar(
            select(Credential.id).where(Credential.id == credential_id, Credential.owner_id == user.id)
        ):
            raise LookupError("Credential not found")
    host = (urlsplit(config.start_urls[0]).hostname or "site").removeprefix("www.")
    job = ScrapingJob(
        owner_id=user.id, project_id=project.id, schema_id=payload.schema_id, name=(payload.name or "").strip() or f"{host}, {utcnow():%d %b %H:%M} UTC", instruction=payload.instruction.strip(), priority=payload.priority,
        config=config.model_dump(mode="json"), status=JobStatus.QUEUED, desired_state=DesiredState.RUN,
    )  # fmt: skip
    session.add(job)
    await session.flush()
    await session.refresh(job)
    return job


async def set_job_state(session: AsyncSession, job: ScrapingJob, action: Action) -> None:
    """Record what the user wants. Bots notice within a second; the scheduler updates the job once they have.

    The caller commits. Raises ValueError with a readable reason when the action makes no sense now.
    """
    if job.status in FINAL_JOB_STATUSES:
        raise ValueError(
            f"This job already {'finished' if job.status == JobStatus.COMPLETED else job.status}. Rerun it to start again."
        )
    if job.desired_state == DesiredState.STOP:
        raise ValueError("This job is already stopping.")
    open_bots = (
        Bot.job_id == job.id,
        Bot.status.not_in(FINAL_BOT_STATUSES),
        Bot.desired_state != DesiredState.STOP,
    )
    if action == "pause":
        if job.desired_state == DesiredState.PAUSE:
            raise ValueError("This job is already paused.")
        job.desired_state = DesiredState.PAUSE
        await session.execute(update(Bot).where(*open_bots).values(desired_state=DesiredState.PAUSE))
        await session.execute(
            update(Bot)
            .where(Bot.job_id == job.id, Bot.status.in_((BotStatus.QUEUED, BotStatus.IDLE)))
            .values(status=BotStatus.PAUSED, current_task="")
        )
    elif action == "resume":
        if job.desired_state != DesiredState.PAUSE:
            raise ValueError("This job is not paused.")
        job.desired_state = DesiredState.RUN
        if job.status == JobStatus.PAUSED:
            job.status = JobStatus.RUNNING if job.started_at else JobStatus.QUEUED
        await session.execute(update(Bot).where(*open_bots).values(desired_state=DesiredState.RUN))
        # The scheduler queues idle bots that have work.
        await session.execute(
            update(Bot)
            .where(Bot.job_id == job.id, Bot.status == BotStatus.PAUSED)
            .values(status=BotStatus.IDLE)
        )
    else:
        job.desired_state = DesiredState.STOP
        job.status = JobStatus.STOPPING
        await session.execute(
            update(Bot)
            .where(Bot.job_id == job.id, Bot.status.not_in(FINAL_BOT_STATUSES))
            .values(desired_state=DesiredState.STOP)
        )
        await session.execute(
            update(Bot)
            .where(Bot.job_id == job.id, Bot.status.in_((BotStatus.QUEUED, BotStatus.IDLE, BotStatus.PAUSED)))
            .values(status=BotStatus.STOPPED, current_task="", finished_at=utcnow())
        )
    await session.flush()
    await session.refresh(job)


async def set_bot_state(session: AsyncSession, bot: Bot, action: Action) -> None:
    """Same for a single bot. The caller commits."""
    job = await session.get_one(ScrapingJob, bot.job_id)
    if job.status in FINAL_JOB_STATUSES or bot.status in FINAL_BOT_STATUSES:
        raise ValueError("This bot has already finished.")
    if job.desired_state == DesiredState.STOP or bot.desired_state == DesiredState.STOP:
        raise ValueError("This bot is already stopping.")
    if action == "pause":
        if bot.desired_state == DesiredState.PAUSE:
            raise ValueError("This bot is already paused.")
        bot.desired_state = DesiredState.PAUSE
        if bot.status not in LIVE_BOT_STATUSES:
            bot.status = BotStatus.PAUSED
    elif action == "resume":
        if bot.desired_state != DesiredState.PAUSE:
            raise ValueError("This bot is not paused.")
        if job.desired_state == DesiredState.PAUSE:
            raise ValueError("The whole job is paused. Resume the job first.")
        bot.desired_state = DesiredState.RUN
        if bot.status == BotStatus.PAUSED:
            bot.status = BotStatus.IDLE
    else:
        bot.desired_state = DesiredState.STOP
        if bot.status not in LIVE_BOT_STATUSES:
            bot.status = BotStatus.STOPPED
            bot.finished_at = utcnow()
    bot.current_task = "" if bot.status not in LIVE_BOT_STATUSES else bot.current_task
    await session.flush()
    await session.refresh(bot)
