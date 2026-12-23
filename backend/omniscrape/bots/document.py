from __future__ import annotations

import asyncio
import uuid

from omniscrape.bots.base import Bot
from omniscrape.bots.registry import register
from omniscrape.db.models import CrawledPage, CrawlTarget
from omniscrape.db.session import session_scope
from omniscrape.enums import TargetKind, TargetStatus
from omniscrape.extraction.documents import document_kind, extract_document
from omniscrape.net.urls import content_hash
from omniscrape.orchestration import frontier


@register(
    type="document",
    label="Document",
    description="Extracts text, tables and metadata from PDF, Word, Excel, PowerPoint, CSV, text and Markdown files",
    consumes=(TargetKind.DOCUMENT,),
    uses_network=True,
    order=40,
)
class DocumentBot(Bot):
    concurrency = 2  # parsing is CPU-bound

    async def setup(self) -> None:
        self.fetcher = self.ctx.fetcher()

    async def close(self) -> None:
        if hasattr(self, "fetcher"):
            await self.fetcher.aclose()

    async def handle(self, target: CrawlTarget) -> None:
        ctx = self.ctx
        ctx.current_task = f"Reading {target.url}"
        if "blob_key" in target.meta:
            meta = target.meta
            body, content_type, final_url, status, elapsed = (
                await ctx.storage.get(meta["blob_key"]),
                meta["content_type"],
                meta["final_url"],
                meta["status_code"],
                meta["elapsed_ms"],
            )
        else:
            result = await self.fetcher.fetch(
                target.url, accept="*/*", max_bytes=ctx.settings.max_document_bytes
            )
            ctx.counters.bytes += len(result.body)
            body, content_type, final_url, status, elapsed = (
                result.body,
                result.content_type,
                result.final_url,
                result.status_code,
                result.elapsed_ms,
            )
        drafts = await asyncio.to_thread(
            extract_document,
            final_url,
            content_type,
            body,
            ctx.schema if "custom" in ctx.data_types else None,
        )
        summary = next((d.data for d in drafts if d.record_type == "document"), {})
        if ctx.schema and "documents" not in ctx.data_types:  # the user asked for specific fields only
            drafts = [d for d in drafts if d.record_type == ctx.schema.entity]
        async with session_scope() as session:
            page = CrawledPage(
                id=uuid.uuid4(), job_id=ctx.job_id, bot_id=ctx.bot_id, url=target.url, final_url=final_url, url_hash=target.url_hash, depth=target.depth, status_code=status, content_type=content_type[:255], content_length=len(body),
                content_hash=content_hash(body), title=str(summary.get("title") or final_url.rsplit("/", 1)[-1])[:1000], elapsed_ms=elapsed, page_metadata={"kind": document_kind(final_url, content_type), "records": len(drafts)},
            )  # fmt: skip
            session.add(page)
            await session.flush()
            records = await ctx.save_records(session, drafts, page_id=page.id, fallback_url=final_url)
            await frontier.settle(session, target, ctx.bot_id, TargetStatus.DONE)
        ctx.counters.pages += 1
        ctx.log(
            "success",
            "document.read",
            f"{page.title}: {len(records)} records",
            url=target.url,
            bytes=len(body),
        )
        await ctx.announce_records(records)
