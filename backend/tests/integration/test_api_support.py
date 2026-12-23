"""Fixtures and builders shared by the API and export tests. Import the fixtures by their *_fixture names."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.db.models import (
    Bot,
    CrawledPage,
    CrawlTarget,
    ExtractedRecord,
    ScrapingJob,
    ScrapingProject,
    User,
)
from omniscrape.enums import JobStatus, RecordStatus
from omniscrape.security.tokens import issue_token

ORIGIN = "http://localhost:5173"  # in the default OMNI_CORS_ORIGINS
MISSING = "00000000-0000-4000-8000-000000000000"


@dataclass
class Account:
    user: User
    client: AsyncClient

    async def ok(self, method: str, path: str, status: int = 200, **options: Any) -> Any:
        """Send a request, insist on the status, and return the JSON."""
        response = await self.client.request(method, path, **options)
        assert response.status_code == status, f"{method} {path}: {response.status_code} {response.text}"
        return response.json() if response.content else None

    async def error(self, method: str, path: str, status: int, **options: Any) -> str:
        """Same for a failure. Returns the readable detail."""
        detail = (await self.ok(method, path, status, **options))["detail"]
        return detail if isinstance(detail, str) else "; ".join(item["msg"] for item in detail)


def client_for(app: Any, token: str | None = None, **options: Any) -> AsyncClient:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    return AsyncClient(transport=transport, base_url="http://test/api/v1", headers=headers, **options)


@pytest_asyncio.fixture(name="app")
async def app_fixture(db: AsyncSession, redis: Any) -> AsyncIterator[Any]:
    from omniscrape.api.app import create_app

    app = create_app()
    yield app
    await app.state.live.close()


async def add_user(db: AsyncSession, email: str, role: str = "member") -> User:
    user = User(email=email, password_hash="x", display_name=email.split("@")[0], role=role)
    db.add(user)
    await db.commit()
    return user


@pytest_asyncio.fixture(name="anna")
async def anna_fixture(app: Any, db: AsyncSession) -> AsyncIterator[Account]:
    user = await add_user(db, "anna@example.com")
    async with client_for(app, issue_token(user)[0]) as client:
        yield Account(user, client)


@pytest_asyncio.fixture(name="ben")
async def ben_fixture(app: Any, db: AsyncSession) -> AsyncIterator[Account]:
    user = await add_user(db, "ben@example.com")
    async with client_for(app, issue_token(user)[0]) as client:
        yield Account(user, client)


@pytest_asyncio.fixture(name="admin")
async def admin_fixture(app: Any, db: AsyncSession) -> AsyncIterator[Account]:
    user = await add_user(db, "admin@example.com", "admin")
    async with client_for(app, issue_token(user)[0]) as client:
        yield Account(user, client)


async def add_job(
    db: AsyncSession,
    user: User,
    *,
    name: str = "Openings",
    status: JobStatus = JobStatus.COMPLETED,
    project: ScrapingProject | None = None,
    **values: Any,
) -> ScrapingJob:
    if project is None:
        project = ScrapingProject(owner_id=user.id, name=f"Project {uuid.uuid4().hex[:6]}")
        db.add(project)
        await db.flush()
    config = values.pop("config", {"start_urls": ["https://example.com/jobs"]})
    job = ScrapingJob(
        owner_id=user.id, project_id=project.id, name=name, status=status, config=config, **values
    )
    db.add(job)
    await db.commit()
    return job


async def add_bot(db: AsyncSession, job: ScrapingJob, **values: Any) -> Bot:
    bot = Bot(
        job_id=job.id, **({"bot_type": "discovery", "name": "Discovery Bot", "status": "completed"} | values)
    )
    db.add(bot)
    await db.commit()
    return bot


async def add_page(
    db: AsyncSession, job: ScrapingJob, url: str = "https://example.com/jobs", **values: Any
) -> CrawledPage:
    page = CrawledPage(
        job_id=job.id, url=url, final_url=url, url_hash=uuid.uuid4().hex, status_code=200, **values
    )
    db.add(page)
    await db.commit()
    return page


async def add_target(db: AsyncSession, job: ScrapingJob, **values: Any) -> CrawlTarget:
    target = CrawlTarget(
        job_id=job.id,
        url_hash=uuid.uuid4().hex,
        **({"kind": "page", "url": "https://example.com/x"} | values),
    )
    db.add(target)
    await db.commit()
    return target


async def add_records(
    db: AsyncSession, job: ScrapingJob, *data: dict[str, Any], **values: Any
) -> list[ExtractedRecord]:
    defaults = {
        "record_type": "job_opening",
        "source_url": "https://example.com/jobs",
        "method": "selectors",
        "status": RecordStatus.VALID,
        "confidence": 0.9,
    }
    records = [
        ExtractedRecord(job_id=job.id, data=item, fingerprint=uuid.uuid4().hex, **(defaults | values))
        for item in data
    ]
    db.add_all(records)
    await db.commit()
    return records
