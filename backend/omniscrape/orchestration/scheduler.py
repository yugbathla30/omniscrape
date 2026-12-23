"""The loop that keeps jobs moving. One scheduler leads at a time; extra copies stand by.

Every decision is made from the database, so a restarted scheduler picks up exactly where the last one stopped.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import uuid
from datetime import timedelta

import structlog
from redis.asyncio import Redis
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.bots.registry import spec_for
from omniscrape.config import get_settings
from omniscrape.contracts import JobConfig
from omniscrape.db.base import utcnow
from omniscrape.db.models import (
    Bot,
    BotAssignment,
    CrawledPage,
    CrawlTarget,
    ExportJob,
    ExtractedRecord,
    ScrapingJob,
    WorkerNode,
)
from omniscrape.db.session import session_scope
from omniscrape.enums import (
    FINAL_BOT_STATUSES,
    FINAL_JOB_STATUSES,
    LIVE_BOT_STATUSES,
    BotStatus,
    BotType,
    DesiredState,
    ErrorClass,
    JobStatus,
    RecordStatus,
    TargetStatus,
)
from omniscrape.errors import advice_for
from omniscrape.orchestration import frontier
from omniscrape.orchestration.broker import enqueue_bot, enqueue_export, enqueue_prepare
from omniscrape.orchestration.events import log_event, publish
from omniscrape.orchestration.lifecycle import handle_crash
from omniscrape.orchestration.views import bots_out, job_out, work_for
from omniscrape.schemas import ExportOptions, ExportOut

log = structlog.get_logger()

LEADER_KEY = "omni:scheduler:leader"
REQUEUE_AFTER_SECONDS = 30
_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"
_RENEW = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('pexpire', KEYS[1], ARGV[2]) end return 0"


class Scheduler:
    def __init__(self, redis: Redis):
        self.redis = redis
        self.settings = get_settings()
        self.token = uuid.uuid4().hex
        self._published: dict[uuid.UUID, str] = {}
        self._stopping = asyncio.Event()

    # ---- leadership

    async def lead(self) -> bool:
        ttl = 10_000
        if await self.redis.set(LEADER_KEY, self.token, nx=True, px=ttl):
            return True
        return bool(await self.redis.eval(_RENEW, 1, LEADER_KEY, self.token, ttl))  # type: ignore[misc]

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, self._stopping.set)
        log.info("scheduler started")
        while not self._stopping.is_set():
            try:
                if await self.lead():
                    await self.tick()
            except Exception:
                log.exception("scheduler tick failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), self.settings.scheduler_interval_seconds)
        with contextlib.suppress(Exception):
            await self.redis.eval(_RELEASE, 1, LEADER_KEY, self.token)  # type: ignore[misc]

    # ---- one round

    async def tick(self) -> None:
        async with session_scope() as session:
            if expired := await frontier.expire_leases(session, self.settings.target_max_attempts):
                log.warning("leases expired", count=expired)
        await self.recover_lost_bots()
        await self.recover_lost_jobs()
        async with session_scope() as session:
            jobs = list(
                await session.scalars(
                    select(ScrapingJob.id)
                    .where(ScrapingJob.status.in_((JobStatus.RUNNING, JobStatus.PAUSED, JobStatus.STOPPING)))
                    .order_by(ScrapingJob.priority, ScrapingJob.created_at)
                )
            )
        for job_id in jobs:
            try:
                async with session_scope() as session:
                    await self.advance(session, job_id)
            except Exception:
                log.exception("could not advance job", job_id=str(job_id))
        self._published = {k: v for k, v in self._published.items() if k in jobs}

    async def recover_lost_bots(self) -> None:
        """A live bot that stopped reporting lost its worker: a killed container, a dead machine."""
        cutoff = utcnow() - timedelta(seconds=self.settings.bot_stale_seconds)
        async with session_scope() as session:
            lost = (
                await session.execute(
                    select(Bot.id, Bot.run_token).where(
                        Bot.status.in_(LIVE_BOT_STATUSES), Bot.heartbeat_at < cutoff
                    )
                )
            ).all()
        for bot_id, token in lost:
            async with session_scope() as session:
                await handle_crash(session, bot_id, token, "it stopped responding")
        async with session_scope() as session:
            await session.execute(
                delete(WorkerNode).where(WorkerNode.heartbeat_at < utcnow() - timedelta(minutes=10))
            )

    async def recover_lost_jobs(self) -> None:
        """Planning messages can be lost with Redis, and a planning process can be killed."""
        now = utcnow()
        async with session_scope() as session:
            await session.execute(
                update(ScrapingJob)
                .where(
                    ScrapingJob.status == JobStatus.PREPARING,
                    ScrapingJob.updated_at < now - timedelta(minutes=10),
                )
                .values(status=JobStatus.QUEUED, updated_at=now - timedelta(hours=1))
            )
            waiting = list(
                await session.scalars(
                    select(ScrapingJob.id).where(
                        ScrapingJob.status == JobStatus.QUEUED,
                        ScrapingJob.desired_state == DesiredState.RUN,
                        ScrapingJob.updated_at < now - timedelta(seconds=REQUEUE_AFTER_SECONDS),
                    )
                )
            )
            exports = list(
                await session.scalars(
                    select(ExportJob.id).where(
                        ExportJob.status == "queued",
                        ExportJob.updated_at < now - timedelta(seconds=REQUEUE_AFTER_SECONDS),
                    )
                )
            )
            stopped = await session.scalars(
                select(ScrapingJob).where(
                    ScrapingJob.status.in_((JobStatus.QUEUED, JobStatus.STOPPING)),
                    ScrapingJob.desired_state == DesiredState.STOP,
                    ScrapingJob.started_at.is_(None),
                    ScrapingJob.updated_at < now - timedelta(seconds=3),
                )
            )
            for job in stopped:
                job.status, job.finished_at = JobStatus.STOPPED, now
        for job_id in waiting:
            if await self._first_in(f"prepare:{job_id}"):
                enqueue_prepare(job_id)
        for export_id in exports:
            if await self._first_in(f"export:{export_id}"):
                enqueue_export(export_id)

    async def _first_in(self, key: str, seconds: int = REQUEUE_AFTER_SECONDS) -> bool:
        return bool(await self.redis.set(f"omni:sent:{key}", 1, nx=True, ex=seconds))

    # ---- one job

    async def advance(self, session: AsyncSession, job_id: uuid.UUID) -> None:
        job = await session.scalar(
            select(ScrapingJob).where(ScrapingJob.id == job_id).with_for_update(skip_locked=True)
        )
        if job is None or job.status in FINAL_JOB_STATUSES:
            return
        bots = list(await session.scalars(select(Bot).where(Bot.job_id == job.id).order_by(Bot.created_at)))
        changed = self._converge(bots)
        await self._refresh_totals(session, job, bots)
        live = [b for b in bots if b.status in LIVE_BOT_STATUSES]

        if job.desired_state == DesiredState.STOP:
            if not live:
                await self._finish(session, job, bots, JobStatus.STOPPED)
                return
        elif job.started_at and (utcnow() - job.started_at).total_seconds() > self.settings.max_job_seconds:
            await self._stop_overdue(session, job, bots)
        elif job.desired_state == DesiredState.PAUSE:
            job.status = JobStatus.RUNNING if live else JobStatus.PAUSED
        else:
            job.status = JobStatus.RUNNING
            stats = await frontier.stats_by_kind(session, job.id)
            raw = (
                await session.scalar(
                    select(func.count()).where(
                        ExtractedRecord.job_id == job.id, ExtractedRecord.status == RecordStatus.RAW
                    )
                )
                or 0
            )
            queued: list[Bot] = []
            for bot in bots:
                if bot.status == BotStatus.IDLE and self._has_work(bot, stats, raw):
                    bot.status, bot.current_task = BotStatus.QUEUED, "Waiting for a free worker"
                    changed.append(bot)
                    queued.append(bot)
                elif bot.status == BotStatus.QUEUED and await self._first_in(f"bot:{bot.id}"):
                    queued.append(
                        bot
                    )  # its message may be stuck behind a busy worker; a second copy is harmless
            if queued:
                await session.flush()
                views = await bots_out(session, queued)
                await session.commit()  # before the messages, so a fast worker sees the new status
                for bot, view in zip(queued, views, strict=True):
                    await self._first_in(f"bot:{bot.id}")
                    enqueue_bot(bot.id, job.priority)
                    await publish(self.redis, job.owner_id, "bot.updated", job.id, view)
                await self._publish_job(session, job)
                return
            if (
                not live
                and not any(b.status == BotStatus.QUEUED for b in bots)
                and await self._nothing_left(session, job, bots, stats, raw)
            ):
                return
        await session.flush()
        for view in await bots_out(session, changed):
            await publish(self.redis, job.owner_id, "bot.updated", job.id, view)
        await self._publish_job(session, job)

    @staticmethod
    def _converge(bots: list[Bot]) -> list[Bot]:
        """Settle bots without a process on what people asked for."""
        changed = []
        for bot in bots:
            if bot.status in LIVE_BOT_STATUSES or bot.status in FINAL_BOT_STATUSES:
                continue
            before = bot.status
            if bot.desired_state == DesiredState.STOP:
                bot.status, bot.finished_at = BotStatus.STOPPED, utcnow()
            elif bot.desired_state == DesiredState.PAUSE:
                bot.status = BotStatus.PAUSED
            elif bot.status == BotStatus.PAUSED:
                bot.status = BotStatus.IDLE
            if bot.status != before:
                bot.current_task = ""
                changed.append(bot)
        return changed

    @staticmethod
    def _has_work(bot: Bot, stats: dict[tuple[str, str], frontier.KindStats], raw: int) -> bool:
        return raw > 0 if bot.bot_type == BotType.VALIDATION else work_for(bot, stats).ready > 0

    async def _refresh_totals(self, session: AsyncSession, job: ScrapingJob, bots: list[Bot]) -> None:
        job.pages_crawled = (
            await session.scalar(select(func.count()).where(CrawledPage.job_id == job.id)) or 0
        )
        job.records_extracted = (
            await session.scalar(
                select(func.count()).where(
                    ExtractedRecord.job_id == job.id,
                    ExtractedRecord.status.in_((RecordStatus.RAW, RecordStatus.VALID)),
                )
            )
            or 0
        )
        job.failed_requests = (
            await session.scalar(
                select(func.count()).where(
                    CrawlTarget.job_id == job.id,
                    CrawlTarget.status.in_((TargetStatus.FAILED, TargetStatus.BLOCKED)),
                )
            )
            or 0
        )
        job.bytes_downloaded = sum(b.bytes_downloaded for b in bots)

    async def _nothing_left(
        self,
        session: AsyncSession,
        job: ScrapingJob,
        bots: list[Bot],
        stats: dict[tuple[str, str], frontier.KindStats],
        raw: int,
    ) -> bool:
        """No bot is running or queued. Finish the job, or close work that nobody can do so that the next round finishes it."""
        able = [b for b in bots if b.status not in FINAL_BOT_STATUSES]
        if any(b.status == BotStatus.PAUSED and self._has_work(b, stats, raw) for b in able):
            return False  # waiting for a person to resume that bot
        if any(counts.waiting or counts.leased for counts in stats.values()):
            # Retries that are backing off, or leases about to expire. Only wait when someone can still take them.
            consumers = {kind for b in able for kind in spec_for(b.bot_type).consumes}
            if any((c.waiting or c.leased) and kind in consumers for (kind, _), c in stats.items()):
                return False
        if any(counts.ready or counts.waiting for counts in stats.values()):
            keep = {kind for b in able for kind in spec_for(b.bot_type).consumes}
            closed = await frontier.skip_kinds(
                session, job.id, keep_kinds=keep, reason="The bot for this kind of work was stopped"
            )
            if closed:
                await log_event(
                    session,
                    self.redis,
                    owner_id=job.owner_id,
                    job_id=job.id,
                    event="job.warning",
                    level="warning",
                    message=f"{closed} addresses were skipped because the bot for them is not running",
                )
                return True
        if raw and any(b.bot_type == BotType.VALIDATION for b in able):
            return False
        await self._finish(session, job, bots, JobStatus.COMPLETED)
        return True

    async def _stop_overdue(self, session: AsyncSession, job: ScrapingJob, bots: list[Bot]) -> None:
        job.desired_state, job.status = DesiredState.STOP, JobStatus.STOPPING
        for bot in bots:
            if bot.status not in FINAL_BOT_STATUSES:
                bot.desired_state = DesiredState.STOP
        await log_event(
            session,
            self.redis,
            owner_id=job.owner_id,
            job_id=job.id,
            event="job.warning",
            level="warning",
            message="The job reached its time limit and is stopping. Results so far are kept",
        )

    async def _finish(
        self, session: AsyncSession, job: ScrapingJob, bots: list[Bot], status: JobStatus
    ) -> None:
        now = utcnow()
        bot_status = BotStatus.COMPLETED if status == JobStatus.COMPLETED else BotStatus.STOPPED
        for bot in bots:
            if bot.status not in FINAL_BOT_STATUSES:
                bot.status, bot.current_task, bot.finished_at = bot_status, "", now
        await session.execute(
            update(BotAssignment)
            .where(BotAssignment.job_id == job.id, BotAssignment.completed_at.is_(None))
            .values(completed_at=now)
        )
        job.status, job.finished_at = status, now
        level, message = "success", f"Finished: {job.pages_crawled} pages, {job.records_extracted} records"
        if status == JobStatus.STOPPED:
            level, message = (
                "info",
                f"Stopped after {job.pages_crawled} pages and {job.records_extracted} records",
            )
        elif job.records_extracted == 0:
            level, message = await self._explain_empty(session, job, bots)
        await log_event(
            session,
            self.redis,
            owner_id=job.owner_id,
            job_id=job.id,
            event=f"job.{job.status}",
            level=level,
            message=message,
            error_class=job.error_class,
            suggestion=advice_for(job.error_class) if job.error_class else None,
        )
        for view in await bots_out(session, bots):
            await publish(self.redis, job.owner_id, "bot.updated", job.id, view)
        config = JobConfig.model_validate(job.config)
        if status == JobStatus.COMPLETED and config.export_on_finish and job.records_extracted:
            export = ExportJob(
                owner_id=job.owner_id,
                job_id=job.id,
                format=config.output_format,
                options=ExportOptions().model_dump(mode="json"),
            )
            session.add(export)
            await session.commit()
            await session.refresh(export)
            enqueue_export(export.id)
            await publish(
                self.redis, job.owner_id, "export.updated", job.id, ExportOut.model_validate(export)
            )
        await self._publish_job(session, job, force=True)

    async def _explain_empty(
        self, session: AsyncSession, job: ScrapingJob, bots: list[Bot]
    ) -> tuple[str, str]:
        """A job without records deserves a reason, and is a failure when no page could be read at all."""
        top = (
            await session.execute(
                select(CrawlTarget.error_class, CrawlTarget.error)
                .where(
                    CrawlTarget.job_id == job.id,
                    or_(
                        CrawlTarget.status.in_((TargetStatus.FAILED, TargetStatus.BLOCKED)),
                        CrawlTarget.error_class == ErrorClass.ROBOTS_DISALLOWED,
                    ),
                )
                .order_by(CrawlTarget.priority.desc(), CrawlTarget.depth)
                .limit(1)
            )
        ).first()
        unchanged = (
            await session.scalar(
                select(func.count()).where(
                    CrawledPage.job_id == job.id, CrawledPage.change_status == "unchanged"
                )
            )
            or 0
        )
        if job.pages_crawled and unchanged == job.pages_crawled:
            return "success", f"Finished: none of the {unchanged} pages changed since the last crawl"
        if job.pages_crawled == 0:
            crashed = next((b.error for b in bots if b.status == BotStatus.FAILED and b.error), None)
            job.status = JobStatus.FAILED
            job.error_class = (
                top.error_class if top else ErrorClass.INTERNAL if crashed else ErrorClass.NO_DATA
            )
            job.error = (top.error if top else crashed) or "No page could be read"
            return "error", f"Failed: {job.error}"
        closed = (
            await session.execute(
                select(CrawlTarget.error_class, func.count().label("pages"))
                .where(CrawlTarget.job_id == job.id, CrawlTarget.status == TargetStatus.BLOCKED)
                .group_by(CrawlTarget.error_class)
                .order_by(func.count().desc())
            )
        ).all()
        blocked = sum(row.pages for row in closed)
        read = max(job.pages_crawled - blocked, 0)  # a closed page counts as visited, not as read
        what = f"{read} page{'' if read == 1 else 's'} {'was' if read == 1 else 'were'} read"
        if blocked >= min(5, max(read, 1)):
            job.error_class = closed[0].error_class
            job.error = f"{what} without a match, and the site keeps {blocked} more closed to bots"
        else:
            job.error_class = ErrorClass.NO_DATA
            job.error = f"{what}, but nothing matched the request"
        return "warning", f"Finished without records: {job.error}"

    async def _publish_job(self, session: AsyncSession, job: ScrapingJob, *, force: bool = False) -> None:
        await session.flush()
        view = await job_out(session, job)
        await session.commit()
        # updated_at moves on every refresh, so compare without it.
        digest = view.model_dump_json(exclude={"updated_at"})
        if force or self._published.get(job.id) != digest:
            self._published[job.id] = digest
            await publish(self.redis, job.owner_id, "job.updated", job.id, view)
