from __future__ import annotations

import asyncio
import uuid

from omniscrape.bots.base import Bot
from omniscrape.bots.registry import register
from omniscrape.contracts import SchemaSpec
from omniscrape.db.models import CrawledPage, CrawlTarget
from omniscrape.db.session import session_scope
from omniscrape.enums import ErrorClass, TargetKind, TargetStatus
from omniscrape.errors import FetchError
from omniscrape.extraction.apis import parse_api
from omniscrape.extraction.text import tokens
from omniscrape.net.urls import content_hash, normalize_url
from omniscrape.orchestration import frontier
from omniscrape.orchestration.targets import endpoint_wanted, new_target, page_kind, relevance


def _wants_versions(schema: SchemaSpec | None) -> bool:
    return schema is not None and not {"release", "version", "build", "changelog"}.isdisjoint(
        tokens(schema.entity)
    )


@register(
    type="api",
    label="API",
    description="Reads JSON, XML and feeds that a site offers openly, follows their pagination, and signs in with a credential you added",
    consumes=(TargetKind.API,),
    uses_network=True,
    order=30,
)
class ApiBot(Bot):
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
            body, content_type, final_url, status, elapsed, headers = (
                await ctx.storage.get(meta["blob_key"]),
                meta["content_type"],
                meta["final_url"],
                meta["status_code"],
                meta["elapsed_ms"],
                {},
            )
        else:
            result = await self.fetcher.fetch(
                target.url,
                accept="application/json, application/xml;q=0.9, text/xml;q=0.9, application/rss+xml;q=0.9, application/atom+xml;q=0.9, */*;q=0.1",
            )
            ctx.counters.bytes += len(result.body)
            body, content_type, final_url, status, elapsed, headers = (
                result.body,
                result.content_type,
                result.final_url,
                result.status_code,
                result.elapsed_ms,
                result.headers,
            )
        if "html" in content_type:
            # A link such as "package.json" on a site for code opens a page about the file
            pages = ctx.job_kinds & {TargetKind.PAGE, TargetKind.RENDER}
            if target.depth and pages and ctx.scope.allows(target.url) and b"<html" in body[:5000].lower():
                await self._hand_over(target)
                return
            raise FetchError(
                "This address returns a web page, not data", ErrorClass.UNSUPPORTED_CONTENT, url=target.url
            )
        payload = await asyncio.to_thread(
            parse_api,
            final_url,
            content_type,
            body,
            ctx.schema if "custom" in ctx.data_types else None,
            headers=headers,
        )
        key = target.meta.get("blob_key") or await ctx.storage.put(body, ".bin")
        async with session_scope() as session:
            page = CrawledPage(
                id=uuid.uuid4(), job_id=ctx.job_id, bot_id=ctx.bot_id, url=target.url, final_url=final_url, url_hash=target.url_hash, depth=target.depth, status_code=status, content_type=content_type[:255], content_length=len(body),
                content_hash=content_hash(body), title=f"{payload.kind.upper()} data", elapsed_ms=elapsed, blob_key=key, page_metadata={"kind": payload.kind, "total": payload.total, "records": len(payload.records)},
            )  # fmt: skip
            session.add(page)
            await session.flush()
            history = payload.versions_only and target.depth > 0 and not _wants_versions(ctx.schema)
            records = await ctx.save_records(
                session, [] if history else payload.records, page_id=page.id, fallback_url=final_url
            )
            links = map(normalize_url, map(self.fetcher.without_key, payload.next_urls))
            following = [u for u in links if u and ctx.scope.in_domain(u)]
            depth = target.depth
            if payload.kind == "openapi":  # a list of endpoints, not the next page of this one
                depth += 1
                following = [u for u in following if endpoint_wanted(u, ctx.config, ctx.plan, ctx.scope)]
            if ctx.config.follow_links and depth <= ctx.config.max_depth:
                await frontier.add_targets(
                    session,
                    ctx.job_id,
                    [
                        new_target(TargetKind.API, u, depth=depth, priority=target.priority, page_id=page.id)
                        for u in following
                    ],
                )
                if TargetKind.PAGE in ctx.job_kinds and target.depth < ctx.config.max_depth:
                    pages = [u for u in map(normalize_url, payload.item_urls) if u and ctx.scope.allows(u)]
                    # The entries of a feed that someone named are what they asked for, so they go before any other link.
                    first = 15 if target.depth == 0 else 5
                    await frontier.add_targets(
                        session,
                        ctx.job_id,
                        [
                            new_target(
                                page_kind(ctx.config, ctx.job_kinds),
                                u,
                                depth=target.depth + 1,
                                priority=first + relevance(u, "", ctx.plan.url_hints),
                            )
                            for u in pages
                        ],
                    )
            await frontier.settle(session, target, ctx.bot_id, TargetStatus.DONE)
        ctx.counters.pages += 1
        ctx.log(
            "success" if records else "info",
            "api.read",
            f"The version history of one item, not a list of items: {target.url}"
            if history
            else f"{len(records)} records from {target.url}",
            url=target.url,
            kind=payload.kind,
            total=payload.total,
            next=following[:3] or None,
        )
        await ctx.announce_records(records)

    async def _hand_over(self, target: CrawlTarget) -> None:
        ctx = self.ctx
        page = new_target(
            page_kind(ctx.config, ctx.job_kinds), target.url, depth=target.depth, priority=target.priority
        )
        async with session_scope() as session:
            await frontier.reassign(session, target, ctx.bot_id, page)
        ctx.log("info", "page.handed_over", f"A web page, not data: {target.url}", url=target.url)
