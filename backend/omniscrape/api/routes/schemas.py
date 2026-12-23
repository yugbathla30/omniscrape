from __future__ import annotations

import uuid

from fastapi import APIRouter, Request
from sqlalchemy import select

from omniscrape.api.deps import (
    CurrentUser,
    PagingDep,
    SessionDep,
    clean_name,
    commit_unique,
    get_owned,
    paged,
)
from omniscrape.db.models import ExtractionSchema
from omniscrape.schemas import Page, SchemaIn, SchemaOut
from omniscrape.security.audit import record_audit

router = APIRouter(prefix="/schemas", tags=["schemas"])

DUPLICATE = "You already have a schema with this name. Choose another one."


@router.get("")
async def list_schemas(user: CurrentUser, session: SessionDep, paging: PagingDep) -> Page[SchemaOut]:
    rows, total = await paged(
        session,
        select(ExtractionSchema)
        .where(ExtractionSchema.owner_id == user.id)
        .order_by(ExtractionSchema.name, ExtractionSchema.id),
        paging,
    )
    return Page(items=[SchemaOut.model_validate(row[0]) for row in rows], total=total)


@router.post("", status_code=201)
async def create_schema(payload: SchemaIn, user: CurrentUser, session: SessionDep) -> SchemaOut:
    schema = ExtractionSchema(
        owner_id=user.id,
        name=clean_name(payload.name),
        description=payload.description,
        definition=payload.definition.model_dump(mode="json"),
    )
    session.add(schema)
    await commit_unique(session, DUPLICATE)
    return SchemaOut.model_validate(schema)


@router.put("/{schema_id}")
async def replace_schema(
    schema_id: uuid.UUID, payload: SchemaIn, user: CurrentUser, session: SessionDep
) -> SchemaOut:
    """Jobs keep the fields they started with; only new jobs use the change."""
    schema = await get_owned(session, ExtractionSchema, schema_id, user)
    schema.name, schema.description, schema.definition = (
        clean_name(payload.name),
        payload.description,
        payload.definition.model_dump(mode="json"),
    )
    await commit_unique(session, DUPLICATE)
    return SchemaOut.model_validate(schema)


@router.delete("/{schema_id}", status_code=204)
async def delete_schema(
    schema_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep
) -> None:
    schema = await get_owned(session, ExtractionSchema, schema_id, user)
    await session.delete(schema)
    record_audit(session, user, "schema.deleted", "schema", schema.id, {"name": schema.name}, request)
    await session.commit()
