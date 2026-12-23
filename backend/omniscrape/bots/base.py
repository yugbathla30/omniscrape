"""What every bot shares: its context, its control signals and its work loop."""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

import structlog
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.config import Settings
from omniscrape.contracts import AuthSpec, ExtractionPlan, JobConfig, RecordDraft, SchemaSpec
from omniscrape.db.models import Bot as BotRow
from omniscrape.db.models import CrawlTarget, ExtractedRecord
from omniscrape.db.session import session_scope
from omniscrape.enums import (
    ACCESS_RESTRICTED_ERRORS,
    BotStatus,
    DesiredState,
    ErrorClass,
    RecordStatus,
    TargetKind,
    TargetStatus,
)
from omniscrape.errors import FetchError, OmniError, advice_for
from omniscrape.extraction.validate import fingerprint
from omniscrape.net.fetcher import SafeFetcher
from omniscrape.net.urls import UrlScope, registrable_domain
from omniscrape.orchestration import frontier
from omniscrape.orchestration.events import publish, write_logs
from omniscrape.orchestration.storage import BlobStore
from omniscrape.schemas import RecordOut

log = structlog.get_logger()

StopReason = Literal["pause", "stop", "shutdown", "fenced"]
SKIPPED_ERRORS = frozenset(
    {ErrorClass.ROBOTS_DISALLOWED, ErrorClass.OUT_OF_SCOPE, ErrorClass.UNSUPPORTED_CONTENT}
)


class Control:
    """Tells the work loop to wind down. The first reason wins, except that losing ownership overrides everything."""

    def __init__(self) -> None:
        self.reason: StopReason | None = None
        self.event = asyncio.Event()

    def request(self, reason: StopReason) -> None:
        if self.reason is None or reason == "fenced":
            self.reason = reason
        self.event.set()

    @property
    def requested(self) -> bool:
        return self.event.is_set()

    async def sleep(self, seconds: float) -> None:
        """Sleep, but wake at once when asked to wind down."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.event.wait(), seconds)

    async def wait(self) -> None:
        await self.event.wait()


@dataclass(slots=True)
class Counters:
    """Totals across restarts: they start from what the database already has."""

    pages: int = 0
    records: int = 0
    errors: int = 0
    bytes: int = 0
    active_seconds: float = 0.0


@dataclass
class BotContext:
    settings: Settings
    redis: Redis
    bot_id: uuid.UUID
    job_id: uuid.UUID
    owner_id: uuid.UUID
    project_id: uuid.UUID
    schema_id: uuid.UUID | None
    bot_name: str
    bot_type: str
    bot_config: dict[str, Any]
    config: JobConfig
    plan: ExtractionPlan
    job_kinds: frozenset[str]  # kinds that some bot of this job consumes
    auth: AuthSpec | None = None
    control: Control = field(default_factory=Control)
    counters: Counters = field(default_factory=Counters)
    storage: BlobStore = field(default_factory=BlobStore)
    current_task: str = "Starting"
    _log_buffer: list[dict[str, Any]] = field(default_factory=list)
    _last_record_event: float = 0.0

    def __post_init__(self) -> None:
        self.schema: SchemaSpec | None = self.plan.extraction_schema
        self.data_types: frozenset[str] = frozenset(self.plan.data_types)
        self.scope = UrlScope(
            self.config.start_urls,
            self.config.allowed_domains,
            self.config.include_patterns,
            self.config.exclude_patterns,
        )
        self.domains = frontier.DomainFilter.from_config(self.bot_config)
        self.sites = len({registrable_domain(url) for url in self.config.start_urls})

    # ---- progress and logs

    def log(self, level: str, event: str, message: str, **context: Any) -> None:
        """One line in the live log. Written in batches by the runtime."""
        self._log_buffer.append(
            {
                "job_id": self.job_id,
                "bot_id": self.bot_id,
                "level": level,
                "event": event,
                "message": message[:2000],
                "context": {k: v for k, v in context.items() if v is not None},
            }
        )

    async def flush_logs(self) -> None:
        while self._log_buffer:
            batch, self._log_buffer = self._log_buffer[:200], self._log_buffer[200:]
            async with session_scope() as session:
                lines = await write_logs(session, batch)
            for line in lines:
                await publish(self.redis, self.owner_id, "log", self.job_id, line)

    def fetcher(self, **overrides: Any) -> SafeFetcher:
        """The only way a bot reaches the network. Every rule about where and how fast lives behind it."""

        def on_retry(url: str, attempt: int, wait: float, error: Exception) -> None:
            self.log(
                "warning", "request.retry", f"Trying again in {wait:.1f} s: {error}", url=url, attempt=attempt
            )

        options: dict[str, Any] = {
            "redis": self.redis,
            "scope": self.scope.in_domain,
            "auth": self.auth,
            "crawl_delay": self.config.crawl_delay_seconds,
            "max_concurrency": self.config.max_concurrency,
            "timeout": self.config.page_timeout_seconds,
            "on_retry": on_retry,
        }
        return SafeFetcher(self.settings, **(options | overrides))

    # ---- saving

    async def save_records(
        self,
        session: AsyncSession,
        drafts: Sequence[RecordDraft],
        *,
        page_id: uuid.UUID | None,
        fallback_url: str,
    ) -> list[ExtractedRecord]:
        """Store raw records. The Validation bot normalizes and deduplicates them later."""
        rows = [
            ExtractedRecord(
                id=uuid.uuid4(), job_id=self.job_id, bot_id=self.bot_id, page_id=page_id, schema_id=self.schema_id if self.schema and draft.record_type == self.schema.entity else None,
                record_type=draft.record_type[:63], source_url=draft.source_url or fallback_url, data=draft.data, method=draft.method[:40], confidence=draft.confidence, is_detail=draft.is_detail,
                fingerprint=fingerprint(draft.record_type, draft.data), dedupe_keys=[], status=RecordStatus.RAW, issues=[],
            )
            for draft in drafts if draft.data
        ]  # fmt: skip
        session.add_all(rows)
        await session.flush()
        return rows

    async def announce_records(self, rows: Sequence[ExtractedRecord]) -> None:
        """Call after commit. Sends a sample, so a page with 500 rows doesn't flood the browser."""
        self.counters.records += len(rows)
        now = time.monotonic()
        if rows and now - self._last_record_event > 0.25:
            self._last_record_event = now
            for row in rows[:3]:
                await publish(
                    self.redis, self.owner_id, "record.created", self.job_id, RecordOut.model_validate(row)
                )


WEB_KINDS = (TargetKind.PAGE, TargetKind.RENDER)
MAX_REFUSALS = 5
GAVE_UP = "Left alone, because the site kept turning the bots away"


class Bot(ABC):
    """One bot run. Lives in its own process, so a crash, a leak or a kill only affects this bot."""

    kinds: ClassVar[tuple[str, ...]] = ()  # set from the registry by the runtime
    concurrency: ClassVar[int | None] = None  # None means the job's max_concurrency

    def __init__(self, ctx: BotContext):
        self.ctx = ctx
        self._idle_since: float | None = None

    async def setup(self) -> None:  # noqa: B027  (optional hook)
        """Open what the bot needs for its whole run."""

    async def close(self) -> None:  # noqa: B027
        """Release it. Always called."""

    @abstractmethod
    async def handle(self, target: CrawlTarget) -> None:
        """Work on one target and settle it, in one transaction with its results. Raise OmniError to report a failure."""

    async def run(self) -> None:
        """Lease and handle targets until there is nothing left or the bot is told to wind down."""
        limit = self.concurrency or self.ctx.config.max_concurrency
        running: set[asyncio.Task[None]] = set()
        async for target in self.targets(lambda: limit - len(running)):
            task = asyncio.create_task(self.process(target))
            running.add(task)
            task.add_done_callback(running.discard)
        if running:
            await self.finish_in_flight(running)

    async def finish_in_flight(self, running: set[asyncio.Task[None]]) -> None:
        _done, late = await asyncio.wait(running, timeout=self.ctx.settings.stop_grace_seconds)
        for task in late:
            task.cancel()
        await asyncio.gather(*late, return_exceptions=True)

    async def targets(self, free_slots: Callable[[], int]) -> AsyncIterator[CrawlTarget]:
        """Yield leased targets as slots free up. Ends when the bot should exit."""
        ctx = self.ctx
        while not ctx.control.requested:
            free = free_slots()
            if free <= 0:
                await ctx.control.sleep(0.05)
                continue
            async with session_scope() as session:
                batch = await frontier.claim(
                    session,
                    job_id=ctx.job_id,
                    bot_id=ctx.bot_id,
                    kinds=self.kinds,
                    limit=free,
                    lease_seconds=ctx.settings.target_lease_seconds,
                    max_pages=ctx.config.max_pages,
                    domains=ctx.domains,
                    sites=ctx.sites,
                )
            if batch:
                self._idle_since = None
                for target in batch:
                    yield target
            elif await self.idle(free):
                return

    async def idle(self, free: int) -> bool:
        """Nothing to lease. Wait a moment; return True when it is time to give the slot back."""
        ctx = self.ctx
        limit = self.concurrency or ctx.config.max_concurrency
        if free < limit:  # still working on something
            await ctx.control.sleep(0.15)
            return False
        now = time.monotonic()
        self._idle_since = self._idle_since or now
        ctx.current_task = "Waiting for work"
        async with session_scope() as session:
            if not await frontier.open_work(session, ctx.job_id):
                return True
            waited = now - self._idle_since
            if waited > ctx.settings.bot_idle_max_seconds:
                return True
            if waited > ctx.settings.bot_idle_exit_seconds and await session.scalar(
                select(BotRow.id).where(BotRow.status == BotStatus.QUEUED).limit(1)
            ):
                return True
        await ctx.control.sleep(0.3)
        return False

    async def process(self, target: CrawlTarget) -> None:
        await self.process_with(target, lambda: self.handle(target))

    # ---- a site that keeps turning us away has said what it wants

    def _refusals(self, target: CrawlTarget) -> str:
        return f"omni:refused:{self.ctx.job_id}:{target.domain}"

    async def _given_up(self, target: CrawlTarget) -> bool:
        """Every bot of the job counts together. One page that opens again starts the count over."""
        if (
            target.kind not in WEB_KINDS
            or int(await self.ctx.redis.get(self._refusals(target)) or 0) < MAX_REFUSALS
        ):
            return False
        async with session_scope() as session:
            await frontier.settle(session, target, self.ctx.bot_id, TargetStatus.SKIPPED, error=GAVE_UP)
        return True

    async def _note_refusal(self, target: CrawlTarget) -> None:
        ctx, key = self.ctx, self._refusals(target)
        times = await ctx.redis.incr(key)
        await ctx.redis.expire(key, 7 * 86_400)
        if times < MAX_REFUSALS:
            return
        async with session_scope() as session:
            left = await frontier.skip_domain(
                session, ctx.job_id, target.domain, kinds=WEB_KINDS, reason=GAVE_UP
            )
        if times == MAX_REFUSALS:
            ctx.log(
                "warning",
                "site.refused",
                f"{target.domain} turned the bots away {MAX_REFUSALS} times in a row, so its other pages are left alone",
                suggestion=advice_for(ErrorClass.REFUSED),
                skipped=left,
            )

    async def process_with(self, target: CrawlTarget, work: Callable[[], Awaitable[None]]) -> None:
        """Do the work and turn any failure into a settled target, a log line and advice."""
        ctx = self.ctx
        try:
            if await self._given_up(target):
                return
            await work()
            if target.kind in WEB_KINDS:
                await ctx.redis.delete(self._refusals(target))
        except asyncio.CancelledError:
            raise  # the runtime gives the lease back
        except frontier.LeaseLost:
            ctx.log("warning", "target.lost", "Another bot took over this address", url=target.url)
        except OmniError as exc:
            await self._settle_failure(target, exc)
        except Exception as exc:
            log.exception("bot handler failed", url=target.url)
            await self._settle_failure(
                target, FetchError(f"{type(exc).__name__}: {exc}", ErrorClass.INTERNAL, url=target.url)
            )

    async def _settle_failure(self, target: CrawlTarget, exc: OmniError) -> None:
        ctx = self.ctx
        kind = exc.error_class
        context = {
            "url": target.url,
            "error_class": kind,
            "status_code": exc.status_code,
            "suggestion": advice_for(kind),
        }
        retry_in: float | None = None
        if exc.transient and target.attempts < ctx.settings.target_max_attempts:
            retry_in = max(exc.retry_after or 0, 5.0 * 2 ** (target.attempts - 1))
            ctx.log(
                "warning",
                "target.retry",
                f"{exc.message}. Next try in {retry_in:.0f} s",
                attempt=target.attempts,
                **context,
            )
            status = TargetStatus.PENDING
        elif kind in SKIPPED_ERRORS:
            ctx.log("info", "target.skipped", exc.message, **context)
            status = TargetStatus.SKIPPED
        elif kind in ACCESS_RESTRICTED_ERRORS:
            ctx.counters.errors += 1
            ctx.log("warning", "target.blocked", exc.message, **context)
            status = TargetStatus.BLOCKED
        else:
            ctx.counters.errors += 1
            ctx.log("error", "target.failed", exc.message, **context)
            status = TargetStatus.FAILED
        with contextlib.suppress(frontier.LeaseLost):
            async with session_scope() as session:
                await frontier.settle(
                    session,
                    target,
                    ctx.bot_id,
                    status,
                    error_class=kind,
                    error=exc.message,
                    retry_in=retry_in,
                )
        if kind in (ErrorClass.CAPTCHA, ErrorClass.REFUSED) and target.kind in WEB_KINDS:
            await self._note_refusal(target)


async def finish_bot(
    session: AsyncSession,
    bot_id: uuid.UUID,
    run_token: uuid.UUID,
    status: BotStatus,
    *,
    error: str | None = None,
    task: str = "",
) -> bool:
    """Write the bot's final status for this run. False when another run already owns the bot."""
    values: dict[str, Any] = {
        "status": status,
        "run_token": None,
        "current_task": task,
        "cpu_percent": 0.0,
        "memory_mb": 0.0,
        "worker_id": None,
    }
    if error is not None:
        values["error"] = error[:2000]
    result = await session.execute(
        update(BotRow)
        .where(BotRow.id == bot_id, BotRow.run_token == run_token)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount > 0  # type: ignore[attr-defined]


async def desired_state(session: AsyncSession, bot_id: uuid.UUID) -> DesiredState:
    return DesiredState(
        await session.scalar(select(BotRow.desired_state).where(BotRow.id == bot_id)) or DesiredState.STOP
    )
