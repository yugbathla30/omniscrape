"""Files that belong to rows about to be deleted."""

from __future__ import annotations

from dataclasses import dataclass

import structlog
from sqlalchemy import any_, literal, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Text

from omniscrape.db.models import CrawledPage, ExportJob, ScrapingJob
from omniscrape.db.session import session_scope
from omniscrape.orchestration.storage import BlobStore

log = structlog.get_logger()


@dataclass(slots=True)
class JobFiles:
    """Collect before deleting the rows, delete once that is committed."""

    exports: list[str]
    pages: list[str]

    @classmethod
    async def of(cls, session: AsyncSession, which_jobs: object) -> JobFiles:
        jobs = select(ScrapingJob.id).where(which_jobs)  # type: ignore[arg-type]
        exports = await session.scalars(
            select(ExportJob.file_key).where(ExportJob.job_id.in_(jobs), ExportJob.file_key.is_not(None))
        )
        pages = await session.scalars(
            select(CrawledPage.blob_key)
            .where(CrawledPage.job_id.in_(jobs), CrawledPage.blob_key.is_not(None))
            .distinct()
        )
        return cls([key for key in exports if key], [key for key in pages if key])

    async def delete(self) -> None:
        """Page files are shared by every job that saw the same content, so keep those that are still in use."""
        used: set[str | None] = set()
        if self.pages:
            async with session_scope() as session:
                used = set(
                    await session.scalars(
                        select(CrawledPage.blob_key)
                        .where(CrawledPage.blob_key == any_(literal(self.pages, ARRAY(Text))))
                        .distinct()
                    )
                )
        store = BlobStore()
        for key in [*self.exports, *(page for page in self.pages if page not in used)]:
            try:
                await store.delete(key)
            except (OSError, ValueError) as exc:
                log.warning("file not deleted", key=key, error=str(exc))
