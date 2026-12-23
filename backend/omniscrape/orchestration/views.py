"""Turn rows into API shapes, with the numbers that need a query."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.bots.registry import spec_for
from omniscrape.db.models import Bot, CrawlTarget, ExtractedRecord, ScrapingJob
from omniscrape.enums import ACTIVE_JOB_STATUSES, FINAL_BOT_STATUSES, BotType, RecordStatus, TargetStatus
from omniscrape.errors import advice_for
from omniscrape.orchestration.frontier import DomainFilter, KindStats, stats_by_kind
from omniscrape.schemas import BotOut, JobOut


def _matches(filter: DomainFilter, domain: str) -> bool:
    if filter.others:
        return domain not in filter.others
    return not filter.mine or domain in filter.mine


def work_for(bot: Bot, stats: dict[tuple[str, str], KindStats]) -> KindStats:
    """Add up the targets one bot is responsible for."""
    kinds, domains = spec_for(bot.bot_type).consumes, DomainFilter.from_config(bot.config)
    total = KindStats()
    for (kind, domain), counts in stats.items():
        if kind in kinds and _matches(domains, domain):
            total.ready += counts.ready
            total.waiting += counts.waiting
            total.leased += counts.leased
            total.finished += counts.finished
    return total


async def record_counts(
    session: AsyncSession, job_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[str, int]]:
    counts: dict[uuid.UUID, dict[str, int]] = defaultdict(dict)
    rows = await session.execute(
        select(ExtractedRecord.job_id, ExtractedRecord.status, func.count())
        .where(ExtractedRecord.job_id.in_(job_ids))
        .group_by(ExtractedRecord.job_id, ExtractedRecord.status)
    )
    for job_id, status, count in rows:
        counts[job_id][status] = count
    return counts


async def address_counts(
    session: AsyncSession, job_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[str, int]]:
    counts: dict[uuid.UUID, dict[str, int]] = defaultdict(dict)
    rows = await session.execute(
        select(CrawlTarget.job_id, CrawlTarget.status, func.count())
        .where(CrawlTarget.job_id.in_(job_ids))
        .group_by(CrawlTarget.job_id, CrawlTarget.status)
    )
    for job_id, status, count in rows:
        counts[job_id][status] = count
    return counts


async def jobs_out(session: AsyncSession, jobs: Sequence[ScrapingJob]) -> list[JobOut]:
    """Jobs for a list, with their counts from two queries for all of them together."""
    ids = [job.id for job in jobs]
    queues, records = await address_counts(session, ids), await record_counts(session, ids)
    views = []
    for job in jobs:
        view = JobOut.model_validate(job)
        view.suggestion = advice_for(job.error_class) if job.error_class else None
        view.queue, view.record_counts = queues.get(job.id, {}), records.get(job.id, {})
        views.append(view)
    return views


async def bots_out(session: AsyncSession, bots: Sequence[Bot]) -> list[BotOut]:
    if not bots:
        return []
    job_ids = list({bot.job_id for bot in bots})
    names = dict(
        (await session.execute(select(ScrapingJob.id, ScrapingJob.name).where(ScrapingJob.id.in_(job_ids))))
        .tuples()
        .all()
    )
    stats = {job_id: await stats_by_kind(session, job_id) for job_id in job_ids}
    checking = [bot.job_id for bot in bots if bot.bot_type == BotType.VALIDATION]
    records = await record_counts(session, checking) if checking else {}
    views = []
    for bot in bots:
        view = BotOut.model_validate(bot)
        view.job_name = names.get(bot.job_id)
        if bot.bot_type == BotType.VALIDATION:
            counts = records.get(bot.job_id, {})
            total = sum(counts.values())
            done = total - counts.get(RecordStatus.RAW, 0)
        else:
            work = work_for(bot, stats[bot.job_id])
            done, total = work.finished, work.finished + work.leased + work.ready + work.waiting
        view.progress = (
            round(done / total, 4) if total else (1.0 if bot.status in FINAL_BOT_STATUSES else None)
        )
        views.append(view)
    return views


async def job_out(session: AsyncSession, job: ScrapingJob) -> JobOut:
    return (await jobs_out(session, [job]))[0]


async def queue_length(session: AsyncSession, owner_id: uuid.UUID | None = None) -> int:
    """Targets waiting for a bot across active jobs."""
    query = (
        select(func.count())
        .select_from(CrawlTarget)
        .join(ScrapingJob, ScrapingJob.id == CrawlTarget.job_id)
        .where(CrawlTarget.status == TargetStatus.PENDING, ScrapingJob.status.in_(ACTIVE_JOB_STATUSES))
    )
    if owner_id is not None:
        query = query.where(ScrapingJob.owner_id == owner_id)
    return await session.scalar(query) or 0
