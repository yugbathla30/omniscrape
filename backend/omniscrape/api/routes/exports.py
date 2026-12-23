from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from sqlalchemy import func, select

from omniscrape.api.deps import CurrentUser, PagingDep, SessionDep, get_owned, invalid, paged
from omniscrape.db.models import Bot, ExportJob, ExtractedRecord, ScrapingJob
from omniscrape.enums import ExportFormat, ExportStatus
from omniscrape.export.query import RecordFilter, conditions, one_of
from omniscrape.export.runner import delete_file, export_out, file_path, record_filter, table_available
from omniscrape.export.writers import FORMATS
from omniscrape.orchestration import service
from omniscrape.orchestration.events import publish
from omniscrape.orchestration.redis import get_redis
from omniscrape.schemas import ExportIn, ExportOptions, ExportOut, Page
from omniscrape.security.audit import record_audit

router = APIRouter(tags=["exports"])

MAX_FIELDS = 500
NO_TABLE = "No export database is set. An administrator can set OMNI_EXPORT_POSTGRES_URL."


@router.get("/export-formats")
async def export_formats(user: CurrentUser) -> list[dict[str, Any]]:
    notes = {
        ExportFormat.POSTGRES: "Load it with psql",
        ExportFormat.POSTGRES_TABLE: "Writes a new table into the export database"
        if table_available()
        else NO_TABLE,
        ExportFormat.XLSX: "Starts another sheet after 1,048,575 records",
    }
    return [
        {
            "format": form,
            "label": spec.label,
            "extension": spec.extension,
            "available": form != ExportFormat.POSTGRES_TABLE or table_available(),
            "note": notes.get(form),
        }
        for form, spec in FORMATS.items()
    ]


async def _check_selection(session: SessionDep, job: ScrapingJob, options: ExportOptions) -> None:
    """Every chosen bot and record has to belong to this job."""
    if len(options.fields) > MAX_FIELDS or len(options.record_types) > MAX_FIELDS:
        raise invalid(f"Choose at most {MAX_FIELDS} fields.", "body", "options", "fields")
    bots, records = set(options.bot_ids), set(options.record_ids)
    if bots:
        found = await session.scalar(select(func.count()).where(Bot.job_id == job.id, one_of(Bot.id, bots)))
        if found != len(bots):
            raise HTTPException(404, "Bot not found in this job.")
    if records:
        chosen = conditions(RecordFilter(job_id=job.id, record_ids=records))
        found = await session.scalar(select(func.count(ExtractedRecord.id)).where(*chosen))
        if found != len(records):
            raise HTTPException(
                404, "Some of the chosen records are not in this job. Reload the results and choose again."
            )
    try:
        conditions(record_filter(job.id, options))
    except ValueError as exc:
        raise invalid(str(exc), "body", "options", "filters") from None


@router.post("/exports", status_code=201)
async def create_export(
    payload: ExportIn, request: Request, user: CurrentUser, session: SessionDep
) -> ExportOut:
    job = await get_owned(session, ScrapingJob, payload.job_id, user)
    if payload.format == ExportFormat.POSTGRES_TABLE and not table_available():
        raise HTTPException(409, NO_TABLE)
    await _check_selection(session, job, payload.options)
    export = ExportJob(
        id=uuid.uuid4(),
        owner_id=user.id,
        job_id=job.id,
        format=payload.format,
        options=payload.options.model_dump(mode="json"),
        status=ExportStatus.QUEUED,
    )
    session.add(export)
    record_audit(
        session,
        user,
        "export.created",
        "export",
        export.id,
        {"format": payload.format, "job_id": str(job.id), "job_name": job.name},
        request,
    )
    await session.commit()
    await run_in_threadpool(service.enqueue_export, export.id)
    view = export_out(export, job.name)
    await publish(get_redis(), user.id, "export.updated", job.id, view)
    return view


@router.get("/exports")
async def list_exports(
    user: CurrentUser, session: SessionDep, paging: PagingDep, job_id: uuid.UUID | None = None
) -> Page[ExportOut]:
    statement = (
        select(ExportJob, ScrapingJob.name)
        .join(ScrapingJob, ScrapingJob.id == ExportJob.job_id)
        .where(ExportJob.owner_id == user.id)
    )
    if job_id:
        await get_owned(session, ScrapingJob, job_id, user)
        statement = statement.where(ExportJob.job_id == job_id)
    rows, total = await paged(session, statement.order_by(ExportJob.created_at.desc(), ExportJob.id), paging)
    return Page(items=[export_out(export, job_name) for export, job_name in rows], total=total)


@router.get("/exports/{export_id}/download", response_class=FileResponse)
async def download_export(
    export_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep
) -> FileResponse:
    export = await get_owned(session, ExportJob, export_id, user)
    if export.status != ExportStatus.COMPLETED:
        raise HTTPException(
            409,
            "This export failed. Create a new one."
            if export.status == ExportStatus.FAILED
            else "This export is not ready yet. Try again when it has finished.",
        )
    if export.format == ExportFormat.POSTGRES_TABLE:
        raise HTTPException(
            409,
            f"This export has no file. Its records are in the table {export.options.get('table')} of the export database.",
        )
    path = file_path(export)
    if path is None:
        raise HTTPException(404, "The file is no longer on the server. Create the export again.")
    record_audit(
        session,
        user,
        "export.downloaded",
        "export",
        export.id,
        {"format": export.format, "job_id": str(export.job_id)},
        request,
    )
    await session.commit()
    return FileResponse(
        path, media_type=FORMATS[ExportFormat(export.format)].media_type, filename=export.file_name
    )


@router.delete("/exports/{export_id}", status_code=204)
async def delete_export(
    export_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep
) -> None:
    """An export that is still being written is thrown away as soon as the writer notices."""
    export = await get_owned(session, ExportJob, export_id, user)
    record_audit(
        session,
        user,
        "export.deleted",
        "export",
        export.id,
        {"format": export.format, "job_id": str(export.job_id)},
        request,
    )
    await session.delete(export)
    await session.commit()
    await delete_file(export.file_key)
