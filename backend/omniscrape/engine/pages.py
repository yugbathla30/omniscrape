"""What happens to a page of HTML once it has been fetched or rendered. Shared by the Discovery and Browser bots."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.bots.base import BotContext
from omniscrape.contracts import PageDocument, RecordDraft
from omniscrape.db.models import CrawledPage, CrawlTarget, ScrapingJob
from omniscrape.db.session import session_scope
from omniscrape.enums import ErrorClass, RenderMode, TargetKind, TargetStatus
from omniscrape.errors import FetchError, advice_for
from omniscrape.extraction.apis import find_api_endpoints, is_open_address
from omniscrape.extraction.pipeline import PageAnalysis, analyze_page, extract_content
from omniscrape.jsonable import plain
from omniscrape.llm.extract import LLMExtractor
from omniscrape.net.urls import content_hash, hamming, normalize_url, simhash64, url_hash
from omniscrape.orchestration import frontier
from omniscrape.orchestration.targets import endpoint_wanted, new_target, page_kind, relevance

KEPT_HEADERS = (
    "content-type",
    "content-length",
    "last-modified",
    "etag",
    "cache-control",
    "server",
    "x-powered-by",
    "content-language",
    "x-robots-tag",
    "date",
)
MAX_LINKS_PER_PAGE = 2_000
NEAR_DUPLICATE_BITS = 3
LLM_WORTH_TRYING_BELOW = 0.6


@dataclass(slots=True)
class PreviousPage:
    """The same address from this project's last crawl, for incremental runs."""

    etag: str | None
    last_modified: str | None
    content_hash: str | None


@dataclass(slots=True)
class Fetched:
    """A page body, however it was obtained."""

    url: str
    final_url: str
    status_code: int
    headers: dict[str, str]
    html: str
    content_type: str
    size: int
    elapsed_ms: int
    method: str  # http or browser
    api_calls: list[str] = field(default_factory=list)
    notes: dict[str, object] = field(default_factory=dict)


class PageProcessor:
    def __init__(self, ctx: BotContext, llm: LLMExtractor | None = None):
        self.ctx = ctx
        self.llm = llm
        self._warned: set[str] = set()
        self.wants_records = bool(ctx.data_types & {"custom", "articles", "tables", "comments"})

    # ---- incremental crawling

    async def previous(self, target: CrawlTarget) -> PreviousPage | None:
        if not self.ctx.config.incremental:
            return None
        async with session_scope() as session:
            row = (
                await session.execute(
                    select(CrawledPage.etag, CrawledPage.last_modified, CrawledPage.content_hash)
                    .join(ScrapingJob, ScrapingJob.id == CrawledPage.job_id)
                    .where(
                        CrawledPage.url_hash == target.url_hash,
                        ScrapingJob.project_id == self.ctx.project_id,
                        CrawledPage.job_id != self.ctx.job_id,
                        CrawledPage.status_code < 400,
                    )
                    .order_by(CrawledPage.fetched_at.desc())
                    .limit(1)
                )
            ).first()
        return PreviousPage(*row) if row else None

    async def save_unchanged(
        self,
        target: CrawlTarget,
        *,
        final_url: str,
        status_code: int,
        elapsed_ms: int,
        previous: PreviousPage,
    ) -> None:
        """304 Not Modified: note the visit, reuse the links found last time, extract nothing."""
        ctx = self.ctx
        async with session_scope() as session:
            old = await session.scalar(
                select(CrawledPage)
                .join(ScrapingJob, ScrapingJob.id == CrawledPage.job_id)
                .where(
                    CrawledPage.url_hash == target.url_hash,
                    ScrapingJob.project_id == ctx.project_id,
                    CrawledPage.job_id != ctx.job_id,
                    CrawledPage.blob_key.is_not(None),
                )
                .order_by(CrawledPage.fetched_at.desc())
                .limit(1)
            )
            page = CrawledPage(
                id=uuid.uuid4(), job_id=ctx.job_id, bot_id=ctx.bot_id, url=target.url, final_url=final_url, url_hash=target.url_hash, depth=target.depth, status_code=status_code, elapsed_ms=elapsed_ms, change_status="unchanged",
                etag=previous.etag, last_modified=previous.last_modified, content_hash=previous.content_hash, title=old.title if old else None, description=old.description if old else None, content_type=old.content_type if old else "",
                content_length=old.content_length if old else 0, blob_key=old.blob_key if old else None, internal_links=old.internal_links if old else 0, external_links=old.external_links if old else 0, page_metadata=old.page_metadata if old else {},
            )  # fmt: skip
            session.add(page)
            await session.flush()
            if old and old.blob_key:
                html = (await ctx.storage.get(old.blob_key)).decode("utf-8", errors="replace")
                analysis = await asyncio.to_thread(
                    analyze_page,
                    PageDocument(url=final_url, html=html, depth=target.depth),
                    scope_domain=ctx.scope.in_domain,
                )
                await frontier.add_targets(
                    session, ctx.job_id, self.follow(target, analysis, page.id, found=False)
                )
            await frontier.settle(session, target, ctx.bot_id, TargetStatus.DONE)
        ctx.counters.pages += 1
        ctx.log("info", "page.unchanged", f"Not changed since the last crawl: {target.url}", url=target.url)

    # ---- the main path

    async def process(self, target: CrawlTarget, page: Fetched, previous: PreviousPage | None = None) -> None:
        ctx = self.ctx
        ctx.current_task = f"Reading {target.url}"
        doc = PageDocument(
            url=page.final_url,
            html=page.html,
            status_code=page.status_code,
            headers=page.headers,
            rendered=page.method == "browser",
            depth=target.depth,
        )
        analysis = await asyncio.to_thread(analyze_page, doc, scope_domain=ctx.scope.in_domain)
        if analysis.restriction:
            await self._save_restricted(target, page, analysis)
        can_render = (
            TargetKind.RENDER in ctx.job_kinds
            and ctx.config.render != RenderMode.NEVER
            and page.method != "browser"
        )
        if (analysis.needs_javascript or analysis.infinite_scroll) and page.method != "browser":
            if (
                can_render
            ):  # what the browser sees includes everything in this response, so don't process it twice
                async with session_scope() as session:
                    await frontier.add_targets(
                        session,
                        ctx.job_id,
                        [
                            new_target(
                                TargetKind.RENDER,
                                target.url,
                                depth=target.depth,
                                priority=target.priority + 5,
                                metered=False,
                            )
                        ],
                    )
                    await frontier.settle(session, target, ctx.bot_id, TargetStatus.DONE)
                why = "Built with JavaScript" if analysis.needs_javascript else "Loads more as you scroll"
                ctx.log(
                    "info",
                    "page.needs_browser",
                    f"{why}, passing it to the Browser bot: {target.url}",
                    url=target.url,
                )
                return
            if analysis.needs_javascript:
                self._warn_once(
                    "javascript",
                    "Some pages build their content with JavaScript, so they may look empty",
                    error_class=ErrorClass.NEEDS_JAVASCRIPT,
                    suggestion=advice_for(ErrorClass.NEEDS_JAVASCRIPT),
                )

        digest = (
            content_hash(analysis.text.encode())
            if analysis.text
            else content_hash(page.html.encode("utf-8", errors="replace"))
        )
        change = "new" if previous is None else "unchanged" if previous.content_hash == digest else "changed"
        similarity = simhash64(analysis.text) if len(analysis.text) > 200 else None
        twin = await self._twin(target, digest, similarity, analysis.canonical_url)
        drafts: list[RecordDraft] = []
        if change != "unchanged" and twin is None and self.wants_records:
            drafts = await self._extract(doc)
        blob_key = await ctx.storage.put(page.html.encode("utf-8", errors="replace"), ".html")

        async with session_scope() as session:
            row = CrawledPage(
                id=uuid.uuid4(), job_id=ctx.job_id, bot_id=ctx.bot_id, url=target.url, final_url=page.final_url, canonical_url=analysis.canonical_url, url_hash=target.url_hash, depth=target.depth, status_code=page.status_code,
                content_type=page.content_type[:255], content_length=page.size, content_hash=digest, simhash=similarity, etag=page.headers.get("etag"), last_modified=(page.headers.get("last-modified") or None), change_status=change,
                method=page.method, title=analysis.title, description=analysis.description, internal_links=analysis.internal_links, external_links=analysis.external_links,
                headers={k: v[:500] for k, v in page.headers.items() if k in KEPT_HEADERS}, page_metadata=_jsonable({**analysis.metadata, "language": analysis.language, "hierarchy": analysis.hierarchy[:60], **page.notes}),
                blob_key=blob_key, elapsed_ms=page.elapsed_ms, duplicate_of=twin,
            )  # fmt: skip
            session.add(row)
            await session.flush()
            records = await ctx.save_records(session, drafts, page_id=row.id, fallback_url=page.final_url)
            targets = self.follow(
                target, analysis, row.id, found=bool(records), rendered=page.method == "browser"
            )
            targets += self._data_endpoints(target, doc, page)
            if change != "unchanged" and twin is None:
                targets += self._page_work(target, row.id)
            added = await frontier.add_targets(session, ctx.job_id, targets)
            await frontier.settle(session, target, ctx.bot_id, TargetStatus.DONE)
        ctx.counters.pages += 1
        note = f", {len(records)} record{'s' if len(records) != 1 else ''}" if records else ""
        note += f", {added} new address{'es' if added != 1 else ''}" if added else ""
        ctx.log(
            "info",
            "page.fetched",
            f"{analysis.title or target.url}{note}",
            url=target.url,
            status_code=page.status_code,
            elapsed_ms=page.elapsed_ms,
            method=page.method,
            duplicate=twin is not None or None,
        )
        if records:
            ctx.log(
                "success",
                "records.found",
                f"{len(records)} records on {target.url}",
                url=target.url,
                methods=sorted({r.method for r in records}),
            )
        await ctx.announce_records(records)

    async def _extract(self, doc: PageDocument) -> list[RecordDraft]:
        ctx = self.ctx
        drafts = await asyncio.to_thread(
            extract_content, doc, ctx.schema if "custom" in ctx.data_types else None, ctx.data_types
        )
        if not (self.llm and ctx.schema and "custom" in ctx.data_types):
            return drafts
        custom = [d for d in drafts if d.record_type == ctx.schema.entity]
        if custom and max(d.confidence for d in custom) >= LLM_WORTH_TRYING_BELOW:
            return drafts
        found = await self.llm.extract(doc, ctx.schema)
        if len(found) >= max(1, len(custom)):
            return [d for d in drafts if d not in custom] + found
        return drafts

    async def _twin(
        self, target: CrawlTarget, digest: str, similarity: int | None, canonical: str | None
    ) -> uuid.UUID | None:
        """A page of this job with the same content. Near-identical text only counts when the page itself names the other as canonical."""
        ctx = self.ctx
        same = [CrawledPage.content_hash == digest]
        canonical_hash = (
            url_hash(normalized) if canonical and (normalized := normalize_url(canonical)) else None
        )
        if canonical_hash and canonical_hash != target.url_hash:
            same.append(CrawledPage.url_hash == canonical_hash)
        async with session_scope() as session:
            rows = await session.execute(
                select(CrawledPage.id, CrawledPage.content_hash, CrawledPage.simhash)
                .where(
                    CrawledPage.job_id == ctx.job_id,
                    CrawledPage.url_hash != target.url_hash,
                    CrawledPage.duplicate_of.is_(None),
                    or_(*same),
                )
                .order_by(CrawledPage.fetched_at)
                .limit(5)
            )
            for page_id, other_digest, other_similarity in rows:
                if other_digest == digest or (
                    similarity is not None
                    and other_similarity is not None
                    and hamming(similarity, other_similarity) <= NEAR_DUPLICATE_BITS
                ):
                    return page_id
        return None

    async def _save_restricted(self, target: CrawlTarget, page: Fetched, analysis: PageAnalysis) -> None:
        """Record that the page exists, then report it. Restricted pages are never worked around."""
        assert analysis.restriction is not None
        ctx = self.ctx
        async with session_scope() as session:
            session.add(
                CrawledPage(
                    job_id=ctx.job_id,
                    bot_id=ctx.bot_id,
                    url=target.url,
                    final_url=page.final_url,
                    url_hash=target.url_hash,
                    depth=target.depth,
                    status_code=page.status_code,
                    content_type=page.content_type[:255],
                    content_length=page.size,
                    method=page.method,
                    title=analysis.title,
                    elapsed_ms=page.elapsed_ms,
                    page_metadata={"restriction": str(analysis.restriction)},
                )
            )
        ctx.counters.pages += 1
        reasons = {
            ErrorClass.CAPTCHA: "The site checks that visitors are people here",
            ErrorClass.AUTH_REQUIRED: "The page needs a sign-in",
            ErrorClass.PAYWALL: "The page is behind a paywall",
        }
        raise FetchError(
            reasons.get(analysis.restriction, "Access to the page is restricted"),
            analysis.restriction,
            status_code=page.status_code,
            url=target.url,
        )

    # ---- where to go next

    def follow(
        self,
        target: CrawlTarget,
        analysis: PageAnalysis,
        page_id: uuid.UUID,
        *,
        found: bool,
        rendered: bool = False,
    ) -> list[frontier.NewTarget]:
        """Turn links into work for whichever bot handles them."""
        ctx, config, hints = self.ctx, self.ctx.config, self.ctx.plan.url_hints
        if not config.follow_links:
            return []
        targets: list[frontier.NewTarget] = []
        next_pages = {u for u in map(normalize_url, analysis.next_page_urls) if u and ctx.scope.allows(u)}
        kind = page_kind(config, ctx.job_kinds)
        # The next page of a list is a sibling, not a level deeper, so long lists don't use up the depth. max_pages still bounds them.
        # It is also built like this one, so a list that needed the browser goes straight back to it.
        next_kind = TargetKind.RENDER if rendered else kind
        targets += [
            new_target(next_kind, url, depth=target.depth, priority=30 if found else 12, page_id=page_id)
            for url in sorted(next_pages)
        ]
        depth = target.depth + 1
        if depth > config.max_depth:
            return targets
        for link in analysis.links[:MAX_LINKS_PER_PAGE]:
            url = normalize_url(link.url)
            if not url or url in next_pages or not ctx.scope.allows(url):
                continue
            wanted = {
                "document": TargetKind.DOCUMENT,
                "api": TargetKind.API,
                "page": kind,
                "pagination": kind,
            }.get(link.kind)
            if wanted is None or wanted not in ctx.job_kinds:
                continue
            targets.append(
                new_target(
                    wanted,
                    url,
                    depth=depth,
                    priority=relevance(url, link.text, hints) - depth,
                    page_id=page_id,
                )
            )
        return targets

    def _data_endpoints(
        self, target: CrawlTarget, doc: PageDocument, page: Fetched
    ) -> list[frontier.NewTarget]:
        if TargetKind.API not in self.ctx.job_kinds:
            return []
        ctx = self.ctx
        called = [
            u
            for u in map(normalize_url, page.api_calls)
            if u and ctx.scope.in_domain(u) and is_open_address(u)
        ]
        advertised = [
            u
            for u in map(normalize_url, find_api_endpoints(doc))
            if u and endpoint_wanted(u, ctx.config, ctx.plan, ctx.scope)
        ]
        urls = dict.fromkeys([*called, *advertised])
        return [new_target(TargetKind.API, u, depth=target.depth, priority=15) for u in urls][:50]

    def _page_work(self, target: CrawlTarget, page_id: uuid.UUID) -> list[frontier.NewTarget]:
        """Follow-up work on the stored page, done by other bots without fetching it again."""
        kinds = [
            k
            for k, wanted in (
                (
                    TargetKind.STRUCTURED,
                    "structured" in self.ctx.data_types or "custom" in self.ctx.data_types,
                ),
                (TargetKind.MEDIA, "media" in self.ctx.data_types),
            )
            if wanted and k in self.ctx.job_kinds
        ]
        return [
            new_target(kind, target.url, depth=target.depth, page_id=page_id, metered=False) for kind in kinds
        ]

    def _warn_once(self, key: str, message: str, **context: object) -> None:
        if key not in self._warned:
            self._warned.add(key)
            self.ctx.log("warning", "job.warning", message, **context)


def _jsonable(value: dict[str, object]) -> dict[str, object]:
    """Whatever the page put into its metadata, as plain JSON that PostgreSQL accepts (no NUL characters)."""
    return plain(value)


async def load_page(session: AsyncSession, page_id: uuid.UUID | None) -> CrawledPage | None:
    return await session.get(CrawledPage, page_id) if page_id else None


async def llm_budget(ctx: BotContext) -> bool:
    """One model call from the job's budget, shared by all its bots."""
    key = f"omni:llm-calls:{ctx.job_id}"
    used = await ctx.redis.incr(key)
    if used == 1:
        await ctx.redis.expire(key, 7 * 86_400)
    if used == ctx.settings.llm_max_calls_per_job + 1:
        ctx.log(
            "warning",
            "job.warning",
            f"The job used its {ctx.settings.llm_max_calls_per_job} model calls. Built-in rules do the rest",
        )
    return used <= ctx.settings.llm_max_calls_per_job


__all__ = ["Fetched", "PageProcessor", "PreviousPage", "llm_budget", "load_page"]
