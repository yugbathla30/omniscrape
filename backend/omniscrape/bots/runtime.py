"""Entry point of a bot process: `python -m omniscrape.bots.runtime <bot_id> <run_token>`.

Exit code 0 means the process wrote its own outcome to the database. Anything else is a crash, which the supervisor handles.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import sys
import time
import uuid

import psutil
import structlog
from sqlalchemy import select, update

from omniscrape.bots.base import Bot, BotContext, Counters, desired_state, finish_bot
from omniscrape.bots.registry import spec_for
from omniscrape.config import get_settings
from omniscrape.contracts import AuthSpec, ExtractionPlan, JobConfig
from omniscrape.db.base import utcnow
from omniscrape.db.models import Bot as BotRow
from omniscrape.db.models import BotAssignment, BotMetric, Credential, ScrapingJob
from omniscrape.db.session import dispose_engine, get_engine, session_scope
from omniscrape.enums import BotStatus, DesiredState
from omniscrape.logging import configure_logging
from omniscrape.orchestration import frontier
from omniscrape.orchestration.events import publish
from omniscrape.orchestration.redis import close_redis, get_redis
from omniscrape.orchestration.views import bots_out

log = structlog.get_logger()


async def load_context(bot_id: uuid.UUID, run_token: uuid.UUID) -> BotContext | None:
    async with session_scope() as session:
        row = await session.scalar(select(BotRow).where(BotRow.id == bot_id, BotRow.run_token == run_token))
        if row is None:
            return None
        job = await session.get_one(ScrapingJob, row.job_id)
        kinds = await session.scalars(
            select(BotAssignment.target_kinds).where(BotAssignment.job_id == job.id)
        )
        config = JobConfig.model_validate(job.config)
        auth = None
        if config.credential_id:
            from omniscrape.security.crypto import decrypt

            credential = await session.scalar(
                select(Credential).where(
                    Credential.id == uuid.UUID(config.credential_id), Credential.owner_id == job.owner_id
                )
            )
            if credential:
                auth = AuthSpec(
                    domain=credential.domain,
                    scheme=credential.scheme,
                    secret=decrypt(credential.secret_encrypted),
                    header_name=credential.header_name,
                )  # type: ignore[arg-type]
                credential.last_used_at = utcnow()
        row.status = BotStatus.RUNNING
        row.started_at = row.started_at or utcnow()
        row.finished_at = None
        row.error = None
        return BotContext(
            settings=get_settings().for_identity(config.identity),
            redis=get_redis(),
            bot_id=row.id,
            job_id=job.id,
            owner_id=job.owner_id,
            project_id=job.project_id,
            schema_id=job.schema_id,
            bot_name=row.name,
            bot_type=row.bot_type,
            bot_config=dict(row.config),
            config=config,
            plan=ExtractionPlan.model_validate(job.plan or {}),
            job_kinds=frozenset(kind for group in kinds for kind in group),
            auth=auth,
            counters=Counters(
                row.pages_processed,
                row.records_extracted,
                row.errors_count,
                row.bytes_downloaded,
                row.active_seconds,
            ),
        )


class Heartbeat:
    """Once a second: report progress, prove the bot is alive, keep its leases, and learn what people want."""

    def __init__(self, ctx: BotContext, run_token: uuid.UUID):
        self.ctx = ctx
        self.run_token = run_token
        self.process = psutil.Process()
        self._children: dict[int, psutil.Process] = {}
        self._last = time.monotonic()
        self._last_metric = 0.0
        self._last_lease = 0.0

    def usage(self) -> tuple[float, float]:
        """CPU percent and resident memory in MB for the bot and its children (Chromium)."""
        cpu = memory = 0.0
        found = {p.pid: p for p in [self.process, *self.process.children(recursive=True)]}
        self._children = {
            pid: self._children.get(pid, p) for pid, p in found.items()
        }  # keep objects: cpu_percent needs two samples
        for proc in list(self._children.values()):
            with contextlib.suppress(psutil.Error):
                cpu += proc.cpu_percent(None)
                memory += proc.memory_info().rss
        return round(cpu, 1), round(memory / 1_048_576, 1)

    async def beat(self) -> None:
        ctx, counters = self.ctx, self.ctx.counters
        now = time.monotonic()
        counters.active_seconds += now - self._last
        self._last = now
        cpu, memory = self.usage()
        async with session_scope() as session:
            row = await session.scalar(
                update(BotRow)
                .where(BotRow.id == ctx.bot_id, BotRow.run_token == self.run_token)
                .values(
                    heartbeat_at=utcnow(),
                    current_task=ctx.current_task[:500],
                    pages_processed=counters.pages,
                    records_extracted=counters.records,
                    errors_count=counters.errors,
                    bytes_downloaded=counters.bytes,
                    active_seconds=counters.active_seconds,
                    cpu_percent=cpu,
                    memory_mb=memory,
                )
                .returning(BotRow),
                execution_options={"synchronize_session": False, "populate_existing": True},
            )
            if row is None:
                ctx.control.request("fenced")
                return
            if row.desired_state != DesiredState.RUN and not ctx.control.requested:
                ctx.control.request("pause" if row.desired_state == DesiredState.PAUSE else "stop")
                row.status = BotStatus.STOPPING
            if now - self._last_lease > ctx.settings.target_lease_seconds / 4:
                self._last_lease = now
                await frontier.extend_leases(session, ctx.bot_id, ctx.settings.target_lease_seconds)
            if now - self._last_metric > 5:
                self._last_metric = now
                session.add(
                    BotMetric(
                        bot_id=ctx.bot_id,
                        job_id=ctx.job_id,
                        pages=counters.pages,
                        records=counters.records,
                        errors=counters.errors,
                        bytes_downloaded=counters.bytes,
                        cpu_percent=cpu,
                        memory_mb=memory,
                    )
                )
            await session.flush()
            view = (await bots_out(session, [row]))[0]
        await publish(ctx.redis, ctx.owner_id, "bot.updated", ctx.job_id, view)

    async def run(self) -> None:
        while True:
            try:
                await self.beat()
            except Exception as exc:  # a database hiccup must not kill the bot
                log.warning("heartbeat failed", error=str(exc))
            if self.ctx.control.reason == "fenced":
                return
            await asyncio.sleep(self.ctx.settings.bot_heartbeat_seconds)


async def flush_logs_forever(ctx: BotContext) -> None:
    while True:
        await asyncio.sleep(0.25)
        try:
            await ctx.flush_logs()
        except Exception as exc:
            log.warning("logs not written", error=str(exc))


async def supervise(bot: Bot, ctx: BotContext) -> None:
    """Run the bot. Once asked to wind down, give it the grace period and then cancel it."""
    work = asyncio.create_task(bot.run())
    stop = asyncio.create_task(ctx.control.wait())
    await asyncio.wait({work, stop}, return_when=asyncio.FIRST_COMPLETED)
    stop.cancel()
    if not work.done():
        grace = 0.0 if ctx.control.reason == "fenced" else ctx.settings.stop_grace_seconds + 2
        await asyncio.wait({work}, timeout=grace)
        if not work.done():
            work.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await work


OUTCOMES = {
    "pause": (BotStatus.PAUSED, "bot.paused", "Paused. Finished work is saved"),
    "stop": (BotStatus.STOPPED, "bot.stopped", "Stopped"),
    "shutdown": (
        BotStatus.QUEUED,
        "bot.requeued",
        "The worker is shutting down. This bot will continue on another one",
    ),
    None: (BotStatus.IDLE, "bot.idle", "No work left for now"),
}


async def run_bot(bot_id: uuid.UUID, run_token: uuid.UUID) -> int:
    get_engine(pool_size=4, max_overflow=8)
    ctx = await load_context(bot_id, run_token)
    if ctx is None:
        return 0  # replaced before it started
    structlog.contextvars.bind_contextvars(bot=ctx.bot_name, job_id=str(ctx.job_id))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, ctx.control.request, "shutdown")
    spec = spec_for(ctx.bot_type)
    bot = spec.cls(ctx)
    bot.kinds = spec.consumes  # type: ignore[misc]
    heartbeat = Heartbeat(ctx, run_token)
    background = [asyncio.create_task(heartbeat.run()), asyncio.create_task(flush_logs_forever(ctx))]
    ctx.log("info", "bot.started", f"{ctx.bot_name} is ready", bot_type=ctx.bot_type)
    crashed: BaseException | None = None
    try:
        await bot.setup()
        await supervise(bot, ctx)
    except Exception as exc:
        crashed = exc
        log.exception("bot crashed")
        ctx.log("error", "bot.crashed", f"{type(exc).__name__}: {exc}")
    finally:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(bot.close(), 10)
        for task in background:
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
    if ctx.control.reason != "fenced":
        with contextlib.suppress(Exception):
            await heartbeat.beat()  # final counters
    if crashed is None and ctx.control.reason != "fenced":
        status, event, message = OUTCOMES[ctx.control.reason]
        async with session_scope() as session:
            if ctx.control.reason is None and await desired_state(session, bot_id) == DesiredState.STOP:
                status, event, message = OUTCOMES["stop"]
            await frontier.release_bot_leases(session, bot_id)
            await finish_bot(session, bot_id, run_token, status)
        ctx.log("info", event, message)
    with contextlib.suppress(Exception):
        await ctx.flush_logs()
    if crashed is None and ctx.control.reason != "fenced":
        async with session_scope() as session:
            row = await session.get_one(BotRow, bot_id)
            view = (await bots_out(session, [row]))[0]
        await publish(ctx.redis, ctx.owner_id, "bot.updated", ctx.job_id, view)
    return 1 if crashed else 0


async def _main(bot_id: str, run_token: str) -> int:
    try:
        return await run_bot(uuid.UUID(bot_id), uuid.UUID(run_token))
    finally:
        await close_redis()
        await dispose_engine()


if __name__ == "__main__":
    configure_logging("bot")
    sys.exit(asyncio.run(_main(sys.argv[1], sys.argv[2])))
