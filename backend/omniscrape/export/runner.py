"""Runs one export: pick the records, write the file, report how it went."""

from __future__ import annotations

import asyncio
import errno
import os
import re
import shutil
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Protocol

import psycopg
import structlog
from psycopg import sql
from sqlalchemy import Select, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.config import get_settings
from omniscrape.db.base import utcnow
from omniscrape.db.models import Bot, CrawledPage, ExportJob, ExtractedRecord, ScrapingJob
from omniscrape.db.session import session_factory, session_scope
from omniscrape.enums import ExportFormat, ExportStatus
from omniscrape.export.query import RecordFilter, conditions, job_schema
from omniscrape.export.table import METADATA, Cell, Column, RowBuilder, Survey, plan_columns, slug
from omniscrape.export.writers import FORMATS, FormatSpec, Writer, create_table_sql
from omniscrape.orchestration.events import publish
from omniscrape.orchestration.redis import get_redis
from omniscrape.orchestration.storage import BlobStore
from omniscrape.schemas import ExportOptions, ExportOut

log = structlog.get_logger()

BATCH = 1000
PROGRESS_SECONDS = 2.0
SHOWN_IDS = 100


class ExportError(Exception):
    """A failure whose message can be shown as it is."""


class Sink(Protocol):
    async def write(self, rows: list[Any]) -> None: ...
    async def finish(self) -> None: ...


# ---------------------------------------------------------------- shared with the API


def record_filter(job_id: uuid.UUID, options: ExportOptions) -> RecordFilter:
    return RecordFilter(
        job_id=job_id,
        record_ids=options.record_ids,
        record_types=options.record_types,
        statuses=options.statuses,
        bot_ids=options.bot_ids,
        search=options.search,
        filters=options.filters,
    )


def export_out(export: ExportJob, job_name: str | None) -> ExportOut:
    """Lists and live events carry this, so a selection of thousands of records is cut to the first few and a count."""
    view = ExportOut.model_validate(export)
    view.job_name = job_name
    chosen = view.options.get("record_ids") or []
    if len(chosen) > SHOWN_IDS:
        view.options = view.options | {"record_ids": chosen[:SHOWN_IDS], "record_id_count": len(chosen)}
    return view


def table_available() -> bool:
    return bool(get_settings().export_postgres_url.get_secret_value())


async def delete_file(key: str | None) -> None:
    if key:
        await BlobStore().delete(key)


# ---------------------------------------------------------------- running


async def run_export(export_id: uuid.UUID) -> None:
    """Write one export. Failures end up on the export itself, in words; nothing is raised for them."""
    async with session_scope() as session:
        # "running" is allowed too: the message comes back when the worker that had it died.
        export = await session.scalar(
            update(ExportJob)
            .where(
                ExportJob.id == export_id, ExportJob.status.in_((ExportStatus.QUEUED, ExportStatus.RUNNING))
            )
            .values(status=ExportStatus.RUNNING, record_count=0, error=None)
            .returning(ExportJob)
        )
        if export is None:
            log.info("export skipped: deleted or already done", export_id=str(export_id))
            return
        job = await session.get_one(ScrapingJob, export.job_id)
    await _announce(export, job.name)
    try:
        result = await _write(export, job)
        values: dict[str, Any] = {"status": ExportStatus.COMPLETED, **result}
    except Exception as exc:
        log.exception("export failed", export_id=str(export_id))
        values = {"status": ExportStatus.FAILED, "error": _readable(exc), "record_count": 0}
    if not await _save(export, job.name, values | {"finished_at": utcnow()}):
        await delete_file(values.get("file_key"))  # deleted by its owner in the meantime


async def _write(export: ExportJob, job: ScrapingJob) -> dict[str, Any]:
    options, form = ExportOptions.model_validate(export.options), ExportFormat(export.format)
    spec, count, reported = FORMATS[form], 0, time.monotonic()
    where = conditions(record_filter(job.id, options))
    async with session_factory()() as session:
        # Both passes have to see the same records, even while bots are still adding some.
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        columns = await _survey(session, where, job, options) if spec.tabular else []
        async with _open_sink(export, job, spec, columns) as (sink, result):
            async for batch in _batches(session, where):
                await sink.write(_shape(batch, spec, columns, options))
                count += len(batch)
                if time.monotonic() - reported > PROGRESS_SECONDS:
                    reported = time.monotonic()
                    await _save(export, job.name, {"record_count": count})
            await sink.finish()
    return {"record_count": count, **result()}


async def _survey(
    session: AsyncSession, where: Sequence[Any], job: ScrapingJob, options: ExportOptions
) -> list[Column]:
    survey = Survey()
    async for batch in _partitions(session, select(ExtractedRecord.data).where(*where)):
        await asyncio.to_thread(survey.add_all, [row.data for row in batch])
    return plan_columns(survey, job_schema(job), options.fields, options.include_metadata)


def _batches(session: AsyncSession, where: Sequence[Any]) -> AsyncIterator[Sequence[Any]]:
    record = ExtractedRecord
    return _partitions(
        session,
        select(
            record.id,
            record.job_id,
            record.record_type,
            record.source_url,
            record.data,
            record.method,
            record.confidence,
            record.created_at,
            CrawledPage.fetched_at,
            Bot.name.label("bot_name"),
        )
        .outerjoin(CrawledPage, CrawledPage.id == record.page_id)
        .outerjoin(Bot, Bot.id == record.bot_id)
        .where(*where)
        .order_by(record.created_at, record.id),
    )


async def _partitions(
    session: AsyncSession, statement: Select[*tuple[Any, ...]]
) -> AsyncIterator[Sequence[Any]]:
    """Read through a server-side cursor, so memory use doesn't depend on the number of records."""
    result = await session.stream(statement.execution_options(yield_per=BATCH))
    async for rows in result.partitions():
        yield rows


def _shape(rows: Sequence[Any], spec: FormatSpec, columns: list[Column], options: ExportOptions) -> list[Any]:
    if spec.tabular:
        builder = RowBuilder(columns, options.fields, options.include_metadata)
        return [builder.row(row.data, _metadata(row)) for row in rows]
    return [_document(row, options) for row in rows]


def _metadata(row: Any) -> dict[str, Cell]:
    return {
        "_record_id": str(row.id),
        "_record_type": row.record_type,
        "_source_url": row.source_url,
        "_crawled_at": row.fetched_at or row.created_at,
        "_bot": row.bot_name,
        "_method": row.method,
        "_confidence": row.confidence,
        "_job_id": str(row.job_id),
    }


def _document(row: Any, options: ExportOptions) -> dict[str, Any]:
    data = (
        {field: row.data[field] for field in options.fields if field in row.data}
        if options.fields
        else row.data
    )
    if not options.include_metadata:
        return data
    metadata = _metadata(row) | {"_crawled_at": (row.fetched_at or row.created_at).isoformat()}
    return {(f"{key}_2" if key in METADATA else key): value for key, value in data.items()} | metadata


# ---------------------------------------------------------------- where rows go


class FileSink:
    """Runs a writer in threads, so a large file doesn't stall the event loop."""

    def __init__(self, writer: Writer):
        self.writer = writer

    async def write(self, rows: list[Any]) -> None:
        await asyncio.to_thread(self.writer.write, rows)

    async def finish(self) -> None:
        await asyncio.to_thread(self.writer.close)


class TableSink:
    """COPY into a new table of the export database, in one transaction."""

    def __init__(self, copy: psycopg.AsyncCopy):
        self.copy = copy

    async def write(self, rows: list[list[Cell]]) -> None:
        for row in rows:
            await self.copy.write_row(row)

    async def finish(self) -> None:
        """The surrounding transaction commits."""


@asynccontextmanager
async def _open_sink(
    export: ExportJob, job: ScrapingJob, spec: FormatSpec, columns: list[Column]
) -> AsyncIterator[tuple[Sink, Any]]:
    """Yield the sink and a function that returns what to store on the export once writing is done."""
    table = f"{slug(job.name, size=40).replace('-', '_')}_{export.id.hex[:8]}"
    if spec.writer is None:
        async with _export_database() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(create_table_sql(table, columns).encode())
                async with cursor.copy(sql.SQL("copy {} from stdin").format(sql.Identifier(table))) as copy:
                    yield TableSink(copy), lambda: {"options": export.options | {"table": table}}
        return
    store = BlobStore()
    key = f"exports/{export.id.hex}.{spec.extension}"
    target = store.path_for(key)
    workspace = target.parent / f".tmp-{export.id.hex}"  # same volume, so the final move is a rename
    shutil.rmtree(workspace, ignore_errors=True)  # left behind when a worker died
    workspace.mkdir(parents=True)
    try:
        temporary = workspace / target.name
        writer = await asyncio.to_thread(spec.writer, temporary, columns, table)
        try:
            yield (
                FileSink(writer),
                lambda: {
                    "file_name": f"{slug(job.name)}-{export.created_at:%Y%m%d-%H%M}.{spec.extension}",
                    "file_key": key,
                    "file_size": target.stat().st_size,
                },
            )
        except BaseException:
            _close_quietly(writer)
            raise
        await asyncio.to_thread(os.replace, temporary, target)
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def _close_quietly(writer: Writer) -> None:
    try:
        writer.close()
    except Exception as exc:
        log.debug("writer not closed cleanly", error=str(exc))


@asynccontextmanager
async def _export_database() -> AsyncIterator[psycopg.AsyncConnection]:
    url = get_settings().export_postgres_url.get_secret_value()
    if not url:
        raise ExportError("No export database is set. Ask an administrator to set OMNI_EXPORT_POSTGRES_URL.")
    try:
        connection = await psycopg.AsyncConnection.connect(
            re.sub(r"^postgresql\+\w+://", "postgresql://", url), connect_timeout=10
        )
    except psycopg.Error as exc:
        log.warning("export database not reachable", error=str(exc))
        raise ExportError(
            "The export database could not be reached. Check OMNI_EXPORT_POSTGRES_URL and that the server is up."
        ) from None
    async with connection:  # commits, or rolls back on an error
        yield connection


# ---------------------------------------------------------------- reporting


async def _save(export: ExportJob, job_name: str, values: dict[str, Any]) -> bool:
    """Update the export and tell the dashboard. False when it no longer exists."""
    async with session_scope() as session:
        saved = await session.scalar(
            update(ExportJob).where(ExportJob.id == export.id).values(**values).returning(ExportJob)
        )
    if saved is not None:
        await _announce(saved, job_name)
    return saved is not None


async def _announce(export: ExportJob, job_name: str) -> None:
    await publish(get_redis(), export.owner_id, "export.updated", export.job_id, export_out(export, job_name))


def _readable(exc: Exception) -> str:
    if isinstance(exc, ExportError):
        return str(exc)
    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return "The server ran out of disk space. Free some space or export fewer records."
    if isinstance(exc, psycopg.Error):
        return (
            f"The export database refused the data: {str(exc).splitlines()[0][:300]}"
            if str(exc)
            else "The export database refused the data."
        )
    return f"The export stopped because of an unexpected error ({type(exc).__name__}). Try again; the server log has the details."


def file_path(export: ExportJob) -> Path | None:
    """Where the finished file is, or None when it is gone."""
    if not export.file_key:
        return None
    path = BlobStore().path_for(export.file_key)
    return path if path.is_file() else None
