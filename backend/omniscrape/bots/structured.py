from __future__ import annotations

import asyncio

from omniscrape.bots.base import Bot
from omniscrape.bots.registry import register
from omniscrape.contracts import PageDocument
from omniscrape.db.models import CrawlTarget
from omniscrape.db.session import session_scope
from omniscrape.engine.pages import load_page
from omniscrape.enums import ErrorClass, TargetKind, TargetStatus
from omniscrape.errors import ExtractionError
from omniscrape.extraction.pipeline import extract_structured
from omniscrape.orchestration import frontier


@register(
    type="structured_data",
    label="Structured data",
    description="Reads JSON-LD, schema.org, microdata, OpenGraph and embedded JSON from pages other bots have fetched",
    consumes=(TargetKind.STRUCTURED,),
    order=50,
)
class StructuredDataBot(Bot):
    async def handle(self, target: CrawlTarget) -> None:
        ctx = self.ctx
        ctx.current_task = f"Reading structured data on {target.url}"
        async with session_scope() as session:
            page = await load_page(session, target.page_id)
        if page is None or page.blob_key is None:
            raise ExtractionError("The stored page is gone", ErrorClass.NOT_FOUND, url=target.url)
        html = (await ctx.storage.get(page.blob_key)).decode("utf-8", errors="replace")
        schema = ctx.schema if "custom" in ctx.data_types else None
        doc = PageDocument(url=page.final_url, html=html, depth=page.depth)
        drafts = await asyncio.to_thread(extract_structured, doc, schema)
        if schema and "structured" in ctx.data_types:  # both the requested fields and everything else
            drafts += await asyncio.to_thread(extract_structured, doc, None)
        async with session_scope() as session:
            records = await ctx.save_records(session, drafts, page_id=page.id, fallback_url=page.final_url)
            await frontier.settle(session, target, ctx.bot_id, TargetStatus.DONE)
        ctx.counters.pages += 1
        if records:
            ctx.log(
                "success",
                "structured.found",
                f"{len(records)} structured records on {target.url}",
                url=target.url,
                methods=sorted({r.method for r in records}),
            )
        await ctx.announce_records(records)
