"""The worker process: slots for bots, plus two spare threads so planning and exports never wait behind long crawls."""

from __future__ import annotations

import logging
import os
import signal
import threading
import time

import psutil
import structlog
from dramatiq import Worker
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert

from omniscrape.config import get_settings
from omniscrape.db.base import utcnow
from omniscrape.db.models import WorkerNode
from omniscrape.worker import supervisor

log = structlog.get_logger()


async def _report(slots: int, started_at: object) -> None:
    from omniscrape.db.session import session_scope

    values = {
        "busy": supervisor.busy_slots,
        "slots": slots,
        "cpu_percent": psutil.cpu_percent(None),
        "memory_percent": psutil.virtual_memory().percent,
        "heartbeat_at": utcnow(),
    }
    async with session_scope() as session:
        row = {
            "id": supervisor.WORKER_ID,
            "hostname": os.uname().nodename,
            "pid": os.getpid(),
            "started_at": started_at,
            **values,
        }
        await session.execute(
            insert(WorkerNode).values(**row).on_conflict_do_update(index_elements=["id"], set_=values)
        )


async def _leave() -> None:
    from omniscrape.db.session import session_scope

    async with session_scope() as session:
        await session.execute(delete(WorkerNode).where(WorkerNode.id == supervisor.WORKER_ID))


def run_worker(slots: int | None = None) -> None:
    from omniscrape.orchestration.broker import BOT_QUEUES, TASK_QUEUES, broker

    settings = get_settings()
    slots = slots or settings.worker_slots
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    # Two workers share one broker here on purpose, which Dramatiq reports as a possible mistake.
    logging.getLogger("dramatiq.broker.RedisBroker").addFilter(
        lambda r: "same type twice" not in r.getMessage()
    )
    bots = Worker(broker, queues=set(BOT_QUEUES), worker_threads=slots)
    tasks = Worker(broker, queues=set(TASK_QUEUES), worker_threads=2)
    # Take no more messages than there are free threads (Dramatiq's default is twice as many), so that a full worker doesn't hold
    # bots back that another one could run. The number counts messages in progress, not only waiting ones.
    bots.queue_prefetch, tasks.queue_prefetch = slots, 2
    started_at = utcnow()
    bots.start()
    tasks.start()
    log.info("worker started", slots=slots, worker=supervisor.WORKER_ID)
    while not stop.wait(2.0):
        try:
            supervisor.loop().call(_report, slots, started_at, timeout=10)
        except Exception as exc:
            log.warning("worker heartbeat failed", error=str(exc))
    log.info("worker stopping: bots finish what they are doing and hand back the rest")
    supervisor.shutting_down.set()
    deadline = time.monotonic() + settings.stop_grace_seconds + 12
    while supervisor.busy_slots and time.monotonic() < deadline:
        time.sleep(0.1)
    for worker in (tasks, bots):
        worker.stop(timeout=5_000)
    broker.close()
    try:
        supervisor.loop().call(_leave, timeout=5)
    except Exception as exc:
        log.warning("could not sign off", error=str(exc))
