from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import ColumnElement, func, or_, select, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.api.columns import SAMPLE, columns_for
from omniscrape.api.deps import CurrentUser, Paging, PagingDep, SearchQuery, SessionDep, get_owned, invalid
from omniscrape.db.models import Bot, CrawledPage, ExtractedRecord, ScrapingJob, User
from omniscrape.enums import RecordStatus
from omniscrape.export.query import RecordFilter, conditions, job_schema, sort_keys
from omniscrape.schemas import FieldFilter, PageOut, RecordDetail, RecordFacets, RecordOut, RecordPage
from omniscrape.security.audit import record_audit

router = APIRouter(prefix="/records", tags=["records"])

MAX_FILTERS = 20
MAX_DUPLICATES = 50
_FILTERS = TypeAdapter(list[FieldFilter])


def _parse_filters(raw: str) -> list[FieldFilter]:
    if not raw.strip():
        return []
    try:
        filters = _FILTERS.validate_json(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        raise invalid(
            f"Filters are not valid: {first['msg']}.",
            "query",
            "filters",
            *(str(part) for part in first["loc"]),
        ) from None
    if len(filters) > MAX_FILTERS:
        raise invalid(f"Use at most {MAX_FILTERS} filters.", "query", "filters")
    return filters


@router.get("")
async def list_records(
    user: CurrentUser,
    session: SessionDep,
    paging: PagingDep,
    job_id: uuid.UUID | None = None,
    record_type: Annotated[str | None, Query(max_length=63)] = None,
    status: Annotated[list[RecordStatus] | None, Query()] = None,
    bot_id: uuid.UUID | None = None,
    method: Annotated[str | None, Query(max_length=40)] = None,
    search: SearchQuery = "",
    filters: Annotated[str, Query(max_length=20_000, description="JSON array of {field, op, value}")] = "",
    sort: Annotated[str, Query(min_length=1, max_length=120)] = "created_at",
    order: Literal["asc", "desc"] = "desc",
) -> RecordPage:
    """Without `job_id`: records of all your jobs."""
    job = await get_owned(session, ScrapingJob, job_id, user) if job_id else None
    chosen = RecordFilter(
        job_id=job_id,
        owner_id=user.id,
        record_types=[record_type] if record_type else [],
        statuses=status or [],
        bot_ids=[bot_id] if bot_id else [],
        method=method,
        search=search,
        filters=_parse_filters(filters),
    )
    try:
        where = conditions(chosen)
    except ValueError as exc:
        raise invalid(str(exc), "query", "filters") from None

    total, page_ids, sample_ids = await _find(session, where, sort, order == "desc", paging)
    rows = (
        {
            row.id: row
            for row in await session.scalars(select(ExtractedRecord).where(ExtractedRecord.id.in_(page_ids)))
        }
        if page_ids
        else {}
    )
    schema = job_schema(job) if job else None
    if schema and record_type and record_type != schema.entity:
        schema = None  # its fields say nothing about this kind of record
    return RecordPage(
        items=[RecordOut.model_validate(rows[id]) for id in page_ids if id in rows],
        total=total,
        columns=await columns_for(session, sample_ids, schema),
    )


async def _find(
    session: AsyncSession, where: Sequence[ColumnElement[bool]], sort: str, descending: bool, paging: Paging
) -> tuple[int, list[uuid.UUID], list[uuid.UUID]]:
    """The total, the ids on this page, and a sample of ids, from one pass over the job's records."""
    # PostgreSQL overrates what a search costs and then spends up to two seconds compiling a 100 ms query.
    await session.execute(text("set local jit = off"))
    keys = [key.label(f"key_{number}") for number, key in enumerate(sort_keys(sort))]
    matched = select(ExtractedRecord.id, *keys).where(*where).cte("matched")
    sorting = [
        (matched.c[key.name].desc() if descending else matched.c[key.name].asc()).nulls_last() for key in keys
    ]
    ids = ARRAY(UUID(as_uuid=True))
    page = select(matched.c.id).order_by(*sorting, matched.c.id).limit(paging.limit).offset(paging.offset)
    # Ids are random, so the first ones in id order are a fair sample, and the same one on every page.
    sample = select(matched.c.id).order_by(matched.c.id).limit(SAMPLE)
    total = select(func.count()).select_from(matched)
    row = await session.execute(
        select(
            total.scalar_subquery(),
            func.array(page.scalar_subquery(), type_=ids),
            func.array(sample.scalar_subquery(), type_=ids),
        )
    )
    return tuple(row.one())  # type: ignore[return-value]


@router.get("/facets")
async def record_facets(
    user: CurrentUser, session: SessionDep, job_id: uuid.UUID | None = None
) -> RecordFacets:
    """How many records there are of each kind, for the filter menus."""
    if job_id:
        await get_owned(session, ScrapingJob, job_id, user)
    record = ExtractedRecord
    where = conditions(RecordFilter(job_id=job_id, owner_id=user.id))
    groups = (record.record_type, record.status, record.method, record.bot_id)
    # One pass with a grouping per facet. The mask tells which column a row counts.
    rows = await session.execute(
        select(func.grouping(*groups), *groups, func.count())
        .where(*where)
        .group_by(func.grouping_sets(*groups))
    )
    types: dict[str, int] = {}
    statuses: dict[str, int] = {}
    methods: dict[str, int] = {}
    by_bot: dict[uuid.UUID, int] = {}
    for mask, record_type, status, method, bot_id, count in rows:
        match mask:
            case 0b0111:
                types[record_type] = count
            case 0b1011:
                statuses[status] = count
            case 0b1101:
                methods[method] = count
            case 0b1110 if bot_id:
                by_bot[bot_id] = count
    bots = (
        (await session.scalars(select(Bot).where(Bot.id.in_(by_bot)).order_by(Bot.created_at, Bot.id))).all()
        if by_bot
        else []
    )
    return RecordFacets(
        record_types=_most_common(types),
        statuses=_most_common(statuses),
        methods=_most_common(methods),
        bots=[
            {"id": bot.id, "name": bot.name, "bot_type": bot.bot_type, "count": by_bot[bot.id]}
            for bot in bots
        ],
    )


def _most_common(counts: dict[str, int]) -> dict[str, int]:
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


async def _get_record(session: AsyncSession, id: uuid.UUID, user: User) -> ExtractedRecord:
    record = await session.scalar(
        select(ExtractedRecord)
        .join(ScrapingJob, ScrapingJob.id == ExtractedRecord.job_id)
        .where(ExtractedRecord.id == id, ScrapingJob.owner_id == user.id)
    )
    if record is None:
        raise HTTPException(404, "Record not found.")
    return record


@router.get("/{record_id}")
async def get_record(record_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> RecordDetail:
    """The record, the page it came from, and every other record that is the same thing."""
    record = await _get_record(session, record_id, user)
    page = await session.get(CrawledPage, record.page_id) if record.page_id else None
    original = record.duplicate_of or record.id
    same = or_(
        ExtractedRecord.id == original,
        (ExtractedRecord.status == RecordStatus.DUPLICATE) & (ExtractedRecord.duplicate_of == original),
    )
    others = await session.scalars(
        select(ExtractedRecord)
        .where(ExtractedRecord.job_id == record.job_id, ExtractedRecord.id != record.id, same)
        .order_by(ExtractedRecord.created_at, ExtractedRecord.id)
        .limit(MAX_DUPLICATES)
    )
    return RecordDetail(
        **RecordOut.model_validate(record).model_dump(),
        raw_data=record.raw_data,
        page=PageOut.model_validate(page) if page else None,
        duplicates=[RecordOut.model_validate(other) for other in others],
    )


@router.delete("/{record_id}", status_code=204)
async def delete_record(
    record_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep
) -> None:
    record = await _get_record(session, record_id, user)
    record_audit(
        session,
        user,
        "record.deleted",
        "record",
        record.id,
        {"job_id": str(record.job_id), "record_type": record.record_type},
        request,
    )
    await session.delete(record)
    await session.commit()
