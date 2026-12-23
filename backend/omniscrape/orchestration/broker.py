"""Dramatiq on Redis. Bots, planning and exports are messages; the work inside a bot is rows in crawl_targets."""

from __future__ import annotations

import uuid

import dramatiq
from dramatiq.brokers.redis import RedisBroker
from dramatiq.middleware import AgeLimit, Retries, TimeLimit

from omniscrape.config import get_settings

BOT_QUEUES = ("bots_high", "bots_normal", "bots_low")
TASK_QUEUES = ("prepare", "exports")

broker = RedisBroker(
    url=get_settings().redis_url,
    namespace="omni:queue",
    # A worker that vanishes stops sending heartbeats, and its messages are handed out again.
    heartbeat_timeout=30_000,
    middleware=[
        AgeLimit(),
        TimeLimit(time_limit=float("inf")),
        Retries(max_retries=3, min_backoff=1_000, max_backoff=60_000),
    ],
)
dramatiq.set_broker(broker)


def _run_bot(bot_id: str) -> None:
    from omniscrape.worker.supervisor import supervise_bot

    supervise_bot(uuid.UUID(bot_id))


# One actor per priority band. Workers take the most urgent waiting message first.
run_bot_high = dramatiq.actor(_run_bot, actor_name="run_bot_high", queue_name="bots_high", priority=0)
run_bot_normal = dramatiq.actor(_run_bot, actor_name="run_bot_normal", queue_name="bots_normal", priority=10)
run_bot_low = dramatiq.actor(_run_bot, actor_name="run_bot_low", queue_name="bots_low", priority=20)


@dramatiq.actor(queue_name="prepare", priority=0)
def prepare_job(job_id: str) -> None:
    from omniscrape.worker.supervisor import run_task

    run_task("prepare", uuid.UUID(job_id))


@dramatiq.actor(queue_name="exports", priority=5)
def run_export_job(export_id: str) -> None:
    from omniscrape.worker.supervisor import run_task

    run_task("export", uuid.UUID(export_id))


def enqueue_bot(bot_id: uuid.UUID, job_priority: int) -> None:
    actor = run_bot_high if job_priority <= 3 else run_bot_normal if job_priority <= 6 else run_bot_low
    actor.send(str(bot_id))


def enqueue_prepare(job_id: uuid.UUID) -> None:
    prepare_job.send(str(job_id))


def enqueue_export(export_id: uuid.UUID) -> None:
    run_export_job.send(str(export_id))
