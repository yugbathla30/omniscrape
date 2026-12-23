from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from sqlalchemy import exists, func, select

from omniscrape.api.deps import (
    CurrentUser,
    PagingDep,
    SessionDep,
    clean_name,
    commit_unique,
    get_owned,
    paged,
)
from omniscrape.api.files import JobFiles
from omniscrape.db.models import ScrapingJob, ScrapingProject
from omniscrape.enums import ACTIVE_JOB_STATUSES
from omniscrape.schemas import Page, ProjectIn, ProjectOut
from omniscrape.security.audit import record_audit

router = APIRouter(prefix="/projects", tags=["projects"])

DUPLICATE = "You already have a project with this name. Choose another one."


async def _view(session: SessionDep, project: ScrapingProject) -> ProjectOut:
    jobs, records = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(ScrapingJob.records_extracted), 0)).where(
                ScrapingJob.project_id == project.id
            )
        )
    ).one()
    return ProjectOut.model_validate(project).model_copy(update={"job_count": jobs, "record_count": records})


@router.get("")
async def list_projects(user: CurrentUser, session: SessionDep, paging: PagingDep) -> Page[ProjectOut]:
    totals = (
        select(
            ScrapingJob.project_id,
            func.count().label("jobs"),
            func.sum(ScrapingJob.records_extracted).label("records"),
        )
        .where(ScrapingJob.owner_id == user.id)
        .group_by(ScrapingJob.project_id)
        .subquery()
    )
    statement = (
        select(
            ScrapingProject,
            func.coalesce(totals.c.jobs, 0).label("job_count"),
            func.coalesce(totals.c.records, 0).label("record_count"),
        )
        .outerjoin(totals, totals.c.project_id == ScrapingProject.id)
        .where(ScrapingProject.owner_id == user.id)
        .order_by(ScrapingProject.updated_at.desc(), ScrapingProject.id)
    )
    rows, total = await paged(session, statement, paging)
    return Page(
        items=[
            ProjectOut.model_validate(project).model_copy(update={"job_count": jobs, "record_count": records})
            for project, jobs, records in rows
        ],
        total=total,
    )


@router.post("", status_code=201)
async def create_project(payload: ProjectIn, user: CurrentUser, session: SessionDep) -> ProjectOut:
    project = ScrapingProject(
        owner_id=user.id, name=clean_name(payload.name), description=payload.description
    )
    session.add(project)
    await commit_unique(session, DUPLICATE)
    return await _view(session, project)


@router.patch("/{project_id}")
async def update_project(
    project_id: uuid.UUID, payload: ProjectIn, user: CurrentUser, session: SessionDep
) -> ProjectOut:
    project = await get_owned(session, ScrapingProject, project_id, user)
    project.name = clean_name(payload.name)
    if "description" in payload.model_fields_set:
        project.description = payload.description
    await commit_unique(session, DUPLICATE)
    return await _view(session, project)


@router.delete("/{project_id}", status_code=204)
async def delete_project(
    project_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    background: BackgroundTasks,
) -> None:
    project = await get_owned(session, ScrapingProject, project_id, user, lock=True)
    if await session.scalar(
        select(
            exists().where(ScrapingJob.project_id == project.id, ScrapingJob.status.in_(ACTIVE_JOB_STATUSES))
        )
    ):
        raise HTTPException(
            409, "A job in this project is still active. Stop it first, then delete the project."
        )
    files = await JobFiles.of(session, ScrapingJob.project_id == project.id)
    await session.delete(project)
    record_audit(session, user, "project.deleted", "project", project.id, {"name": project.name}, request)
    await session.commit()
    background.add_task(files.delete)
