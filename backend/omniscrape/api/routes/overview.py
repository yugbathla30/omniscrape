from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from sqlalchemy import ColumnElement, func, literal, or_, select

from omniscrape.api.deps import CurrentUser, SessionDep
from omniscrape.api.routes.jobs import FAILED_TARGETS
from omniscrape.api.workers import list_workers
from omniscrape.db.base import utcnow
from omniscrape.db.models import Bot, CrawledPage, CrawlTarget, ExtractedRecord, ScrapingJob
from omniscrape.enums import ACTIVE_JOB_STATUSES, FINAL_BOT_STATUSES, ErrorClass
from omniscrape.errors import advice_for
from omniscrape.orchestration import service
from omniscrape.orchestration.views import jobs_out

router = APIRouter(tags=["overview"])

RANGES = {"24h": (timedelta(hours=1), 24), "7d": (timedelta(hours=6), 28), "30d": (timedelta(days=1), 30)}
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
RECENT_JOBS = 8


@router.get("/overview")
async def overview(
    user: CurrentUser,
    session: SessionDep,
    period: Annotated[Literal["24h", "7d", "30d"], Query(alias="range")] = "24h",
) -> dict[str, Any]:
    """Pages, records and failures count when they happened. Jobs count when they were created or ran in the range."""
    step, slots = RANGES[period]
    newest = EPOCH + (utcnow() - EPOCH) // step * step
    buckets = [newest - step * back for back in reversed(range(slots))]
    since = buckets[0]
    mine = ScrapingJob.owner_id == user.id
    in_range = or_(
        ScrapingJob.created_at >= since,
        ScrapingJob.finished_at >= since,
        ScrapingJob.status.in_(ACTIVE_JOB_STATUSES),
    )

    def bucket(moment: Any) -> ColumnElement[datetime]:
        return func.date_bin(literal(step), moment, literal(EPOCH)).label("bucket")

    async def counted(
        moment: Any, group: ColumnElement[str] | None, *where: ColumnElement[bool]
    ) -> list[tuple[datetime, str | None, int]]:
        at, columns = bucket(moment), [group] if group is not None else []
        rows = await session.execute(
            select(at, *columns, func.count())
            .join(ScrapingJob, ScrapingJob.id == moment.class_.job_id)
            .where(mine, moment >= since, *where)
            .group_by(at, *columns)
        )
        return [(row[0], row[1] if columns else None, int(row[-1])) for row in rows]

    pages, records, failures = Counter[datetime](), Counter[datetime](), Counter[datetime]()
    by_type, by_class = Counter[str](), Counter[str]()
    for at, _, count in await counted(CrawledPage.fetched_at, None):
        pages[at] += count
    for at, record_type, count in await counted(
        ExtractedRecord.created_at, ExtractedRecord.record_type.label("record_type")
    ):
        records[at] += count
        by_type[record_type or ""] += count
    for at, error_class, count in await counted(
        CrawlTarget.updated_at,
        func.coalesce(CrawlTarget.error_class, ErrorClass.INTERNAL.value).label("error_class"),
        FAILED_TARGETS,
    ):
        failures[at] += count
        by_class[error_class or ""] += count

    jobs, active_jobs = (
        await session.execute(
            select(func.count(), func.count().filter(ScrapingJob.status.in_(ACTIVE_JOB_STATUSES))).where(
                mine, in_range
            )
        )
    ).one()
    active_bots = await session.scalar(
        select(func.count(Bot.id))
        .join(ScrapingJob, ScrapingJob.id == Bot.job_id)
        .where(mine, Bot.status.not_in(FINAL_BOT_STATUSES))
    )
    worked, seconds = (
        await session.execute(
            select(
                func.coalesce(func.sum(Bot.pages_processed), 0),
                func.coalesce(func.sum(Bot.active_seconds), 0.0),
            )
            .join(ScrapingJob, ScrapingJob.id == Bot.job_id)
            .where(mine, in_range)
        )
    ).one()
    recent = await session.scalars(
        select(ScrapingJob)
        .where(mine)
        .order_by(ScrapingJob.created_at.desc(), ScrapingJob.id)
        .limit(RECENT_JOBS)
    )
    fetched, failed = pages.total(), failures.total()
    return {
        "range": period,
        "totals": {
            "jobs": jobs,
            "active_jobs": active_jobs,
            "active_bots": active_bots or 0,
            "pages_crawled": fetched,
            "records_extracted": records.total(),
            "failed_requests": failed,
            "queue_length": await service.queue_length(session, user.id),
            "pages_per_minute": round(worked / seconds * 60, 1) if seconds else 0.0,
            "success_rate": round(fetched / (fetched + failed), 4) if fetched + failed else None,
        },
        "activity": [
            {"bucket": at, "pages": pages[at], "records": records[at], "failures": failures[at]}
            for at in buckets
        ],
        "records_by_type": [{"record_type": name, "count": count} for name, count in by_type.most_common()],
        "failures_by_class": [
            {"error_class": name, "count": count, "suggestion": advice_for(name)}
            for name, count in by_class.most_common()
        ],
        "recent_jobs": await jobs_out(session, list(recent)),
        "workers": await list_workers(session),
    }
