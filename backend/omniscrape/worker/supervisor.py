"""Runs bots and tasks as child processes and deals with how they end. Called from Dramatiq's worker threads."""

from __future__ import annotations

import asyncio
import contextlib
import os
import resource
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import psutil
import structlog
from sqlalchemy import select, update

from omniscrape.bots.registry import spec_for
from omniscrape.config import get_settings
from omniscrape.db.base import utcnow
from omniscrape.db.models import Bot, ScrapingJob
from omniscrape.enums import BotStatus, DesiredState, JobStatus

log = structlog.get_logger()

shutting_down = threading.Event()
busy_slots = 0
_busy_lock = threading.Lock()
WORKER_ID = f"{os.uname().nodename}-{os.getpid()}"


class Loop:
    """One event loop in one thread for the worker's own database work. Engines and Redis clients can't be shared across loops."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, name="worker-loop", daemon=True).start()

    def call[T](
        self, function: Callable[..., Awaitable[T]], *args: Any, timeout: float = 60, **kwargs: Any
    ) -> T:
        async def run() -> T:
            return await function(*args, **kwargs)

        return asyncio.run_coroutine_threadsafe(run(), self._loop).result(timeout)


_loop: Loop | None = None


def loop() -> Loop:
    global _loop
    if _loop is None:
        _loop = Loop()
    return _loop


def _limits() -> None:
    """Runs in the child before exec. Memory is watched from outside, because Chromium reserves huge address ranges."""
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    with contextlib.suppress(ValueError, OSError):
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(max(soft, 4096), hard), hard))


def _spawn(module: str, *args: str) -> subprocess.Popen[bytes]:
    # Its own session, so the whole process group (Chromium included) can be ended together.
    return subprocess.Popen([sys.executable, "-m", module, *args], start_new_session=True, preexec_fn=_limits)  # noqa: S603


def _signal_group(process: subprocess.Popen[bytes], sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, sig)


def _memory_mb(pid: int) -> float:
    total = 0
    with contextlib.suppress(psutil.Error):
        root = psutil.Process(pid)
        for proc in [root, *root.children(recursive=True)]:
            with contextlib.suppress(psutil.Error):
                total += proc.memory_info().rss
    return total / 1_048_576


async def _claim_bot(bot_id: uuid.UUID, token: uuid.UUID) -> tuple[str, str] | None:
    """Take the bot if it is still waiting. Messages can arrive twice; only one claim wins."""
    from omniscrape.db.session import session_scope

    async with session_scope() as session:
        running = select(ScrapingJob.id).where(
            ScrapingJob.status == JobStatus.RUNNING, ScrapingJob.desired_state == DesiredState.RUN
        )
        row = (
            await session.execute(
                update(Bot)
                .where(
                    Bot.id == bot_id,
                    Bot.status == BotStatus.QUEUED,
                    Bot.desired_state == DesiredState.RUN,
                    Bot.job_id.in_(running),
                )
                .values(
                    status=BotStatus.STARTING,
                    run_token=token,
                    worker_id=WORKER_ID,
                    heartbeat_at=utcnow(),
                    current_task="Starting",
                )
                .returning(Bot.bot_type, Bot.name)
                .execution_options(synchronize_session=False)
            )
        ).first()
        return (row.bot_type, row.name) if row else None


async def _after_exit(bot_id: uuid.UUID, token: uuid.UUID, reason: str | None) -> None:
    from omniscrape.db.session import session_scope
    from omniscrape.orchestration.broker import enqueue_bot
    from omniscrape.orchestration.lifecycle import handle_crash

    async with session_scope() as session:
        if reason is not None:
            await handle_crash(session, bot_id, token, reason)
            return
        row = (
            await session.execute(
                select(Bot.status, ScrapingJob.priority)
                .join(ScrapingJob, ScrapingJob.id == Bot.job_id)
                .where(Bot.id == bot_id)
            )
        ).first()
    if row and row.status == BotStatus.QUEUED:  # it wound down because this worker is shutting down
        enqueue_bot(bot_id, row.priority)


async def _wants_stop(bot_id: uuid.UUID, token: uuid.UUID) -> bool:
    from omniscrape.db.session import session_scope

    async with session_scope() as session:
        state = await session.scalar(
            select(Bot.desired_state).where(Bot.id == bot_id, Bot.run_token == token)
        )
        return state is not None and state != DesiredState.RUN


@contextlib.contextmanager
def _slot() -> Any:
    global busy_slots
    with _busy_lock:
        busy_slots += 1
    try:
        yield
    finally:
        with _busy_lock:
            busy_slots -= 1


def supervise_bot(bot_id: uuid.UUID) -> None:
    """Run one bot to the end of its process. Returns normally whatever happens to the bot."""
    if shutting_down.is_set():
        return  # status stays queued; the scheduler sends it again
    settings, token = get_settings(), uuid.uuid4()
    claimed = loop().call(_claim_bot, bot_id, token)
    if claimed is None:
        return
    bot_type, name = claimed
    memory_limit = (
        settings.browser_memory_limit_mb if spec_for(bot_type).needs_browser else settings.bot_memory_limit_mb
    )
    reason: str | None = None
    with _slot():
        process = _spawn("omniscrape.bots.runtime", str(bot_id), str(token))
        log.info("bot process started", bot=name, pid=process.pid)
        terminated_at: float | None = None
        next_check = 0.0
        unwind_since: float | None = None
        while process.poll() is None:
            time.sleep(0.1)
            now = time.monotonic()
            if shutting_down.is_set() and terminated_at is None:
                process.send_signal(
                    signal.SIGTERM
                )  # the bot finishes what it is doing and gives back the rest
                terminated_at = now
            if terminated_at is not None and now - terminated_at > settings.stop_grace_seconds + 8:
                reason = "it did not stop in time and was ended"
                _signal_group(process, signal.SIGKILL)
                break
            if now < next_check:
                continue
            next_check = now + 1.0
            if (used := _memory_mb(process.pid)) > memory_limit:
                reason = f"it used {used:.0f} MB, over its limit of {memory_limit} MB"
                _signal_group(process, signal.SIGKILL)
                break
            with contextlib.suppress(Exception):
                if loop().call(_wants_stop, bot_id, token):
                    unwind_since = unwind_since or now
                    if now - unwind_since > settings.stop_grace_seconds + 8:
                        reason = "it did not stop in time and was ended"
                        _signal_group(process, signal.SIGKILL)
                        break
        code = process.wait()
        _signal_group(process, signal.SIGKILL)  # anything the bot left behind
    if code != 0 and reason is None:
        reason = (
            f"its process ended with {'signal ' + signal.Signals(-code).name if code < 0 else f'code {code}'}"
        )
    log.info("bot process ended", bot=name, code=code, reason=reason)
    loop().call(_after_exit, bot_id, token, reason)


def run_task(kind: str, entity_id: uuid.UUID, timeout: float = 900) -> None:
    """Plan a job or write an export in a child process. Both handle untrusted content, so they get the same isolation."""
    process = _spawn("omniscrape.worker.task", kind, str(entity_id))
    deadline = time.monotonic() + (timeout if kind == "prepare" else 4 * 3600)
    limit = get_settings().bot_memory_limit_mb
    while process.poll() is None:
        time.sleep(0.1)
        if shutting_down.is_set() or time.monotonic() > deadline or _memory_mb(process.pid) > limit:
            _signal_group(process, signal.SIGKILL)
            process.wait()
            loop().call(
                _task_failed,
                kind,
                entity_id,
                "The worker was shut down"
                if shutting_down.is_set()
                else "It took too long or used too much memory",
                shutting_down.is_set(),
            )
            return
    if process.returncode != 0:
        loop().call(_task_failed, kind, entity_id, f"The process ended with code {process.returncode}", False)


async def _task_failed(kind: str, entity_id: uuid.UUID, reason: str, retry: bool) -> None:
    from omniscrape.db.models import ExportJob
    from omniscrape.db.session import session_scope
    from omniscrape.enums import ErrorClass, ExportStatus

    async with session_scope() as session:
        if kind == "prepare":
            values: dict[str, Any] = (
                {"status": JobStatus.QUEUED}
                if retry
                else {
                    "status": JobStatus.FAILED,
                    "error_class": ErrorClass.INTERNAL,
                    "error": reason,
                    "finished_at": utcnow(),
                }
            )
            await session.execute(
                update(ScrapingJob)
                .where(
                    ScrapingJob.id == entity_id,
                    ScrapingJob.status.in_((JobStatus.PREPARING, JobStatus.QUEUED)),
                )
                .values(**values)
            )
        else:
            values = (
                {"status": ExportStatus.QUEUED}
                if retry
                else {"status": ExportStatus.FAILED, "error": reason, "finished_at": utcnow()}
            )
            await session.execute(
                update(ExportJob)
                .where(
                    ExportJob.id == entity_id,
                    ExportJob.status.in_((ExportStatus.RUNNING, ExportStatus.QUEUED)),
                )
                .values(**values)
            )
