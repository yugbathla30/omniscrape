from __future__ import annotations

from omniscrape.bots.base import Bot
from omniscrape.bots.registry import register
from omniscrape.contracts import FetchResult
from omniscrape.db.models import CrawlTarget
from omniscrape.db.session import session_scope
from omniscrape.engine.pages import Fetched, PageProcessor, PreviousPage, llm_budget
from omniscrape.engine.scrapy_engine import crawl
from omniscrape.enums import ErrorClass, TargetKind, TargetStatus
from omniscrape.errors import FetchError
from omniscrape.extraction.documents import document_kind
from omniscrape.llm.base import get_provider
from omniscrape.llm.extract import LLMExtractor
from omniscrape.orchestration import frontier
from omniscrape.orchestration.targets import endpoint_wanted, new_target


@register(
    type="discovery",
    label="Discovery",
    description="Follows links and sitemaps, reads HTML pages and hands other content to the right bot",
    consumes=(TargetKind.PAGE,),
    uses_network=True,
    order=10,
)
class DiscoveryBot(Bot):
    async def setup(self) -> None:
        ctx = self.ctx
        self.fetcher = ctx.fetcher()
        self.provider = get_provider(ctx.settings)
        llm = (
            LLMExtractor(self.provider, ctx.settings, take_call=lambda: llm_budget(ctx))
            if self.provider
            else None
        )
        self.pages = PageProcessor(ctx, llm)

    async def close(self) -> None:
        if hasattr(self, "fetcher"):
            await self.fetcher.aclose()
        if getattr(self, "provider", None):
            await self.provider.aclose()

    async def run(self) -> None:
        await crawl(self)

    async def handle(self, target: CrawlTarget) -> None:
        previous = await self.pages.previous(target)
        result = await self.fetcher.fetch(
            target.url,
            etag=previous.etag if previous else None,
            last_modified=previous.last_modified if previous else None,
        )
        await self.handle_result(target, result, previous)

    async def handle_result(
        self, target: CrawlTarget, result: FetchResult, previous: PreviousPage | None
    ) -> None:
        self.ctx.counters.bytes += len(result.body)
        if result.not_modified and previous:
            await self.pages.save_unchanged(
                target,
                final_url=result.final_url,
                status_code=304,
                elapsed_ms=result.elapsed_ms,
                previous=previous,
            )
            return
        if "html" in result.content_type or (
            not result.content_type and b"<html" in result.body[:2000].lower()
        ):
            page = Fetched(
                result.url,
                result.final_url,
                result.status_code,
                result.headers,
                result.text,
                result.content_type,
                len(result.body),
                result.elapsed_ms,
                "http",
            )
            page.notes = {"redirects": result.redirects} if result.redirects else {}
            await self.pages.process(target, page, previous)
            return
        await self._hand_over(target, result)

    async def _hand_over(self, target: CrawlTarget, result: FetchResult) -> None:
        """The address turned out to be data or a document. Pass on the bytes, so it isn't downloaded twice."""
        ctx = self.ctx
        if any(part in result.content_type for part in ("json", "xml")):
            kind = TargetKind.API
        elif document_kind(result.final_url, result.content_type):
            kind = TargetKind.DOCUMENT
        else:
            raise FetchError(
                f"No extractor for {result.content_type or 'this type of content'}",
                ErrorClass.UNSUPPORTED_CONTENT,
                url=target.url,
            )
        if kind not in ctx.job_kinds:
            raise FetchError(
                f"This is {'data' if kind == TargetKind.API else 'a document'}, but the bot that reads it is not part of this job",
                ErrorClass.UNSUPPORTED_CONTENT,
                url=target.url,
            )
        if (
            kind == TargetKind.API
            and target.depth
            and not endpoint_wanted(target.url, ctx.config, ctx.plan, ctx.scope)
        ):
            async with session_scope() as session:
                await frontier.settle(
                    session, target, ctx.bot_id, TargetStatus.SKIPPED, error="Data about something else"
                )
            ctx.log(
                "info", "page.skipped", f"Skipped data about something else: {target.url}", url=target.url
            )
            return
        key = await ctx.storage.put(result.body, ".bin")
        meta = {
            "blob_key": key,
            "content_type": result.headers.get("content-type", ""),
            "final_url": result.final_url,
            "status_code": result.status_code,
            "elapsed_ms": result.elapsed_ms,
        }
        async with session_scope() as session:
            await frontier.reassign(
                session,
                target,
                ctx.bot_id,
                new_target(kind, target.url, depth=target.depth, priority=target.priority, meta=meta),
            )
        ctx.log(
            "info",
            "page.handed_over",
            f"Passed to the {'API' if kind == TargetKind.API else 'Document'} bot: {target.url}",
            url=target.url,
            content_type=result.content_type,
        )
