from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import ColumnElement, Float, cast, delete, func, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.api.deps import CurrentUser, PagingDep, SearchQuery, SessionDep, get_owned, paged
from omniscrape.api.files import JobFiles
from omniscrape.contracts import JobConfig, SiteProfile
from omniscrape.db.models import (
    Bot,
    BotMetric,
    CrawledPage,
    CrawlTarget,
    ExtractedRecord,
    JobLog,
    ScrapingJob,
    ScrapingProject,
    User,
    WebsiteProfile,
)
from omniscrape.enums import ACTIVE_JOB_STATUSES, ErrorClass, JobStatus, RecordStatus, TargetStatus
from omniscrape.errors import advice_for
from omniscrape.net.urls import registrable_domain
from omniscrape.orchestration import service
from omniscrape.orchestration.events import log_event, publish
from omniscrape.orchestration.redis import get_redis
from omniscrape.orchestration.views import jobs_out
from omniscrape.schemas import BotOut, JobCreate, JobOut, LogOut, Page, PageOut, SiteOut, TargetOut
from omniscrape.security.audit import record_audit

router = APIRouter(prefix="/jobs", tags=["jobs"])

METRIC_POINTS = 200
LogLevel = Literal["debug", "info", "success", "warning", "error"]
FAILED_TARGETS = CrawlTarget.status.in_((TargetStatus.FAILED, TargetStatus.BLOCKED))


async def _start(
    session: AsyncSession,
    user: User,
    payload: JobCreate,
    action: str,
    detail: dict[str, Any],
    request: Request,
) -> JobOut:
    try:
        job = await service.create_job(session, user, payload)
    except LookupError as exc:
        raise HTTPException(404, f"{exc.args[0]}.") from None
    record_audit(
        session,
        user,
        action,
        "job",
        job.id,
        {"name": job.name, "start_urls": payload.config.start_urls[:5], **detail},
        request,
    )
    await session.commit()
    await run_in_threadpool(service.enqueue_prepare, job.id)
    view = await service.job_out(session, job)
    await publish(get_redis(), user.id, "job.updated", job.id, view)
    return view


@router.post("", status_code=201)
async def create_job(payload: JobCreate, request: Request, user: CurrentUser, session: SessionDep) -> JobOut:
    return await _start(session, user, payload, "job.created", {}, request)


@router.get("")
async def list_jobs(
    user: CurrentUser,
    session: SessionDep,
    paging: PagingDep,
    status: Annotated[list[JobStatus] | None, Query()] = None,
    project_id: uuid.UUID | None = None,
    search: SearchQuery = "",
) -> Page[JobOut]:
    statement = select(ScrapingJob).where(ScrapingJob.owner_id == user.id)
    if project_id:
        await get_owned(session, ScrapingProject, project_id, user)
        statement = statement.where(ScrapingJob.project_id == project_id)
    if status:
        statement = statement.where(ScrapingJob.status.in_(status))
    if term := search.strip():
        places = (ScrapingJob.name, ScrapingJob.instruction, ScrapingJob.config["start_urls"].astext)
        statement = statement.where(or_(*(place.icontains(term, autoescape=True) for place in places)))
    rows, total = await paged(
        session, statement.order_by(ScrapingJob.created_at.desc(), ScrapingJob.id), paging
    )
    return Page(items=await jobs_out(session, [row[0] for row in rows]), total=total)


@router.get("/{job_id}")
async def get_job(job_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> JobOut:
    return await service.job_out(session, await get_owned(session, ScrapingJob, job_id, user))


@router.delete("/{job_id}", status_code=204)
async def delete_job(
    job_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep, background: BackgroundTasks
) -> None:
    job = await get_owned(session, ScrapingJob, job_id, user, lock=True)
    if job.status in ACTIVE_JOB_STATUSES:
        raise HTTPException(409, "This job is still active. Stop it first, then delete it.")
    files = await JobFiles.of(session, ScrapingJob.id == job.id)
    record_audit(session, user, "job.deleted", "job", job.id, {"name": job.name}, request)
    await session.execute(delete(ScrapingJob).where(ScrapingJob.id == job.id))
    await session.commit()
    background.add_task(files.delete)


async def _change_state(
    job_id: uuid.UUID, action: service.Action, request: Request, user: User, session: AsyncSession
) -> JobOut:
    job = await get_owned(session, ScrapingJob, job_id, user, lock=True)
    try:
        await service.set_job_state(session, job, action)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    done = {"pause": "paused", "resume": "resumed", "stop": "stopped"}[action]
    record_audit(session, user, f"job.{done}", "job", job.id, {"name": job.name}, request)
    # Commits the change together with the log line.
    await log_event(
        session,
        get_redis(),
        owner_id=user.id,
        job_id=job.id,
        event=f"job.{action}_requested",
        message=f"You asked to {action} this job",
    )
    view = await service.job_out(session, job)
    await publish(get_redis(), user.id, "job.updated", job.id, view)
    return view


@router.post("/{job_id}/pause")
async def pause_job(job_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep) -> JobOut:
    return await _change_state(job_id, "pause", request, user, session)


@router.post("/{job_id}/resume")
async def resume_job(job_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep) -> JobOut:
    return await _change_state(job_id, "resume", request, user, session)


@router.post("/{job_id}/stop")
async def stop_job(job_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep) -> JobOut:
    return await _change_state(job_id, "stop", request, user, session)


@router.post("/{job_id}/rerun", status_code=201)
async def rerun_job(job_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep) -> JobOut:
    """A new job with the same settings. The old one and its results stay."""
    job = await get_owned(session, ScrapingJob, job_id, user)
    payload = JobCreate(
        name=job.name,
        project_id=job.project_id,
        schema_id=job.schema_id,
        instruction=job.instruction,
        priority=job.priority,
        config=JobConfig.model_validate(job.config),
    )
    return await _start(session, user, payload, "job.rerun", {"rerun_of": str(job.id)}, request)


# ---------------------------------------------------------------- what is inside a job


@router.get("/{job_id}/bots")
async def job_bots(job_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> list[BotOut]:
    job = await get_owned(session, ScrapingJob, job_id, user)
    bots = (
        await session.scalars(select(Bot).where(Bot.job_id == job.id).order_by(Bot.created_at, Bot.id))
    ).all()
    return await service.bots_out(session, bots)


@router.get("/{job_id}/logs")
async def job_logs(
    job_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    after_seq: Annotated[int | None, Query(ge=0, le=2**63 - 1)] = None,
    before_seq: Annotated[int | None, Query(ge=0, le=2**63 - 1)] = None,
    level: Annotated[list[LogLevel] | None, Query()] = None,
    bot_id: uuid.UUID | None = None,
    search: SearchQuery = "",
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[LogOut]:
    """Ascending by seq. Follow a job with `after_seq`, scroll back with `before_seq`."""
    job = await get_owned(session, ScrapingJob, job_id, user)
    statement = select(JobLog).where(JobLog.job_id == job.id)
    if after_seq is not None:
        statement = statement.where(JobLog.seq > after_seq)
    if before_seq is not None:
        statement = statement.where(JobLog.seq < before_seq)
    if level:
        statement = statement.where(JobLog.level.in_(level))
    if bot_id:
        statement = statement.where(JobLog.bot_id == bot_id)
    if term := search.strip():
        statement = statement.where(
            or_(
                JobLog.message.icontains(term, autoescape=True),
                JobLog.event.icontains(term, autoescape=True),
                JobLog.context["url"].astext.icontains(term, autoescape=True),
            )
        )
    newest_first = after_seq is None
    rows = (
        await session.scalars(
            statement.order_by(JobLog.seq.desc() if newest_first else JobLog.seq).limit(limit)
        )
    ).all()
    return [LogOut.model_validate(row) for row in (reversed(rows) if newest_first else rows)]


@router.get("/{job_id}/pages")
async def job_pages(
    job_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    paging: PagingDep,
    search: SearchQuery = "",
    change_status: Literal["new", "changed", "unchanged"] | None = None,
) -> Page[PageOut]:
    job = await get_owned(session, ScrapingJob, job_id, user)
    statement = select(CrawledPage).where(CrawledPage.job_id == job.id)
    if change_status:
        statement = statement.where(CrawledPage.change_status == change_status)
    if term := search.strip():
        statement = statement.where(
            or_(
                CrawledPage.url.icontains(term, autoescape=True),
                CrawledPage.title.icontains(term, autoescape=True),
            )
        )
    rows, total = await paged(
        session, statement.order_by(CrawledPage.fetched_at.desc(), CrawledPage.id), paging
    )
    return Page(items=[PageOut.model_validate(row[0]) for row in rows], total=total)


@router.get("/{job_id}/sites")
async def job_sites(job_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> list[SiteOut]:
    """One line for each site of the job, in the order in which they were given."""
    job = await get_owned(session, ScrapingJob, job_id, user)
    sites: dict[str, SiteOut] = {}
    for url in JobConfig.model_validate(job.config).start_urls:
        domain = registrable_domain(url)
        sites.setdefault(domain, SiteOut(domain=domain, url=url))
    counts = await session.execute(
        select(
            CrawlTarget.domain,
            CrawlTarget.status,
            CrawlTarget.metered,
            CrawlTarget.error_class,
            CrawlTarget.error,
            func.count(),
        )
        .where(CrawlTarget.job_id == job.id, CrawlTarget.domain.in_(sites))
        .group_by(
            CrawlTarget.domain,
            CrawlTarget.status,
            CrawlTarget.metered,
            CrawlTarget.error_class,
            CrawlTarget.error,
        )
    )
    weight: dict[str, tuple[int, int]] = {}
    for domain, status, metered, error_class, error, count in counts:
        site = sites[domain]
        if status == TargetStatus.DONE:
            site.read += count if metered else 0
        elif status in (TargetStatus.PENDING, TargetStatus.LEASED):
            site.waiting += count
        elif status == TargetStatus.BLOCKED:
            site.closed += count
        elif status == TargetStatus.FAILED:
            site.failed += count
        else:
            site.skipped += count
        # A refusal or a failure explains more than a page that was only skipped.
        rank = (0 if status == TargetStatus.SKIPPED else 1, count)
        if error_class and rank > weight.get(domain, (-1, 0)):
            weight[domain], site.error_class, site.error = rank, error_class, error
    places = (
        select(CrawlTarget.url_hash, func.min(CrawlTarget.domain).label("domain"))
        .where(CrawlTarget.job_id == job.id, CrawlTarget.domain.in_(sites))
        .group_by(CrawlTarget.url_hash)
        .subquery()
    )
    records = await session.execute(
        select(places.c.domain, func.count())
        .select_from(ExtractedRecord)
        .join(CrawledPage, CrawledPage.id == ExtractedRecord.page_id)
        .join(places, places.c.url_hash == CrawledPage.url_hash)
        .where(ExtractedRecord.job_id == job.id, ExtractedRecord.status != RecordStatus.DUPLICATE)
        .group_by(places.c.domain)
    )
    for domain, count in records:
        sites[domain].records = count
    return list(sites.values())


@router.get("/{job_id}/targets")
async def job_targets(
    job_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    paging: PagingDep,
    status: TargetStatus | None = None,
    kind: Annotated[str | None, Query(max_length=40)] = None,
) -> Page[TargetOut]:
    job = await get_owned(session, ScrapingJob, job_id, user)
    statement = select(CrawlTarget).where(CrawlTarget.job_id == job.id)
    if status:
        statement = statement.where(CrawlTarget.status == status)
    if kind:
        statement = statement.where(CrawlTarget.kind == kind)
    rows, total = await paged(
        session, statement.order_by(CrawlTarget.updated_at.desc(), CrawlTarget.id), paging
    )
    items = [TargetOut.model_validate(row[0]) for row in rows]
    for item in items:
        item.suggestion = advice_for(item.error_class) if item.error_class else None
    return Page(items=items, total=total)


@router.get("/{job_id}/failures")
async def job_failures(job_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> list[dict[str, Any]]:
    """What went wrong, grouped by cause, most frequent first. Includes pages that robots.txt kept us from."""
    job = await get_owned(session, ScrapingJob, job_id, user)
    kind = func.coalesce(CrawlTarget.error_class, ErrorClass.INTERNAL.value)
    newest: ColumnElement[Any] = CrawlTarget.updated_at.desc()
    rows = await session.execute(
        select(
            kind,
            func.count(),
            func.array_agg(aggregate_order_by(CrawlTarget.error, newest)).filter(
                CrawlTarget.error.is_not(None)
            )[1],
            func.array_agg(aggregate_order_by(CrawlTarget.url, newest))[1:5],
        )
        .where(
            CrawlTarget.job_id == job.id,
            or_(
                FAILED_TARGETS,
                (CrawlTarget.status == TargetStatus.SKIPPED)
                & (CrawlTarget.error_class == ErrorClass.ROBOTS_DISALLOWED),
            ),
        )
        .group_by(kind)
        .order_by(func.count().desc(), kind)
    )
    return [
        {
            "error_class": name,
            "count": count,
            "reason": reason or "",
            "suggestion": advice_for(name),
            "sample_urls": urls,
        }
        for name, count, reason, urls in rows
    ]


@router.get("/{job_id}/profiles")
async def job_profiles(job_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> list[SiteProfile]:
    """What each inspected site of the job looks like, in the order in which the sites were given."""
    job = await get_owned(session, ScrapingJob, job_id, user)
    rows = await session.scalars(
        select(WebsiteProfile).where(WebsiteProfile.job_id == job.id).order_by(WebsiteProfile.created_at)
    )
    latest = {row.domain: row.profile for row in rows}
    given = [registrable_domain(url) for url in JobConfig.model_validate(job.config).start_urls]
    order = [*(d for d in dict.fromkeys(given) if d in latest), *(d for d in latest if d not in given)]
    return [SiteProfile.model_validate(latest[domain]) for domain in order]


@router.get("/{job_id}/metrics")
async def job_metrics(job_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> list[dict[str, Any]]:
    """The job over time, summed over its bots."""
    job = await get_owned(session, ScrapingJob, job_id, user)
    first, last = (
        await session.execute(
            select(func.min(BotMetric.sampled_at), func.max(BotMetric.sampled_at)).where(
                BotMetric.job_id == job.id
            )
        )
    ).one()
    if first is None:
        return []
    # Bots report every 5 seconds, so a slot of 10 has a sample from each bot that is running.
    width = max(10.0, (last - first).total_seconds() / (METRIC_POINTS - 1))
    slot = func.floor(func.extract("epoch", BotMetric.sampled_at - first) / cast(width, Float)).label("slot")
    rows = await session.execute(
        select(
            slot,
            BotMetric.bot_id,
            func.max(BotMetric.pages),
            func.max(BotMetric.records),
            func.max(BotMetric.errors),
            func.avg(BotMetric.memory_mb),
            func.avg(BotMetric.cpu_percent),
        )
        .where(BotMetric.job_id == job.id)
        .group_by(slot, BotMetric.bot_id)
        .order_by(slot)
    )
    slots: dict[int, list[Any]] = defaultdict(list)
    for index, *sample in rows:
        slots[int(index)].append(sample)
    totals: dict[
        uuid.UUID, tuple[int, int, int]
    ] = {}  # counters keep their last value after a bot ends; memory and CPU don't
    points = []
    for index in sorted(slots):
        memory = cpu = 0.0
        for bot_id, pages, records, errors, bot_memory, bot_cpu in slots[index]:
            totals[bot_id] = (pages, records, errors)
            memory, cpu = memory + bot_memory, cpu + bot_cpu
        pages, records, errors = (sum(column) for column in zip(*totals.values(), strict=True))
        moment = min(first + timedelta(seconds=(index + 1) * width), last)
        points.append(
            {
                "sampled_at": moment,
                "pages": pages,
                "records": records,
                "errors": errors,
                "memory_mb": round(memory, 1),
                "cpu_percent": round(cpu, 1),
            }
        )
    return points


__all__ = ["FAILED_TARGETS", "router"]
