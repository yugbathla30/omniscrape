from __future__ import annotations

import asyncio

from omniscrape.bots.base import Bot
from omniscrape.bots.registry import register
from omniscrape.contracts import PageDocument, RecordDraft
from omniscrape.db.models import CrawlTarget
from omniscrape.db.session import session_scope
from omniscrape.engine.pages import load_page
from omniscrape.enums import ErrorClass, TargetKind, TargetStatus
from omniscrape.errors import ExtractionError, OmniError
from omniscrape.extraction.pipeline import extract_media, parse_captions, parse_media_probe
from omniscrape.orchestration import frontier

PROBE_BYTES = 128 * 1024
MAX_PROBES_PER_PAGE = 40
MAX_CAPTION_BYTES = 2 * 1024 * 1024
MAX_REMEMBERED = 5_000


@register(
    type="media",
    label="Media metadata",
    description="Lists images, video and audio with alt text and captions. Can also read the first bytes of files for size and format",
    consumes=(TargetKind.MEDIA,),
    uses_network=True,
    order=60,
)
class MediaBot(Bot):
    async def setup(self) -> None:
        # Media often lives on a CDN, so its address may leave the crawl's domains. Every other rule still applies.
        self.fetcher = self.ctx.fetcher(scope=None)
        self._seen: set[str] = set()

    async def close(self) -> None:
        if hasattr(self, "fetcher"):
            await self.fetcher.aclose()

    async def handle(self, target: CrawlTarget) -> None:
        ctx = self.ctx
        ctx.current_task = f"Listing media on {target.url}"
        async with session_scope() as session:
            page = await load_page(session, target.page_id)
        if page is None or page.blob_key is None:
            raise ExtractionError("The stored page is gone", ErrorClass.NOT_FOUND, url=target.url)
        html = (await ctx.storage.get(page.blob_key)).decode("utf-8", errors="replace")
        drafts = await asyncio.to_thread(
            extract_media, PageDocument(url=page.final_url, html=html, depth=page.depth)
        )
        # Logos and icons repeat on every page. One record each is enough.
        fresh = [d for d in drafts if (url := str(d.data.get("url", ""))) and url not in self._seen]
        if len(self._seen) < MAX_REMEMBERED:
            self._seen.update(str(d.data["url"]) for d in fresh)
        for draft in fresh:
            await self._read_captions(draft)
        if ctx.config.probe_media:
            for draft in fresh[:MAX_PROBES_PER_PAGE]:
                if ctx.control.requested:
                    break
                await self._probe(draft)
        async with session_scope() as session:
            records = await ctx.save_records(session, fresh, page_id=page.id, fallback_url=page.final_url)
            await frontier.settle(session, target, ctx.bot_id, TargetStatus.DONE)
        ctx.counters.pages += 1
        if records:
            ctx.log("success", "media.found", f"{len(records)} media files on {target.url}", url=target.url)
        await ctx.announce_records(records)

    async def _read_captions(self, draft: RecordDraft) -> None:
        for track in (draft.data.get("captions") or [])[:3]:
            url = track.get("url") if isinstance(track, dict) else None
            if not url:
                continue
            try:
                result = await self.fetcher.fetch(
                    url,
                    accept="text/vtt, application/x-subrip, text/plain",
                    max_bytes=MAX_CAPTION_BYTES,
                    retries=1,
                )
                self.ctx.counters.bytes += len(result.body)
                track.update(parse_captions(result.text))
            except OmniError as exc:
                self.ctx.log(
                    "warning",
                    "media.captions_unavailable",
                    f"Captions could not be read: {exc.message}",
                    url=url,
                    error_class=exc.error_class,
                )

    async def _probe(self, draft: RecordDraft) -> None:
        url = str(draft.data["url"])
        if not url.startswith(("http://", "https://")):
            return
        try:
            result = await self.fetcher.fetch(url, accept="*/*", first_bytes=PROBE_BYTES, retries=0)
        except OmniError as exc:
            draft.data["probe_error"] = exc.message
            return
        self.ctx.counters.bytes += len(result.body)
        content_range = result.headers.get("content-range", "")
        total = (
            content_range.rsplit("/", 1)[-1]
            if "/" in content_range
            else result.headers.get("content-length", "")
        )
        details = await asyncio.to_thread(
            parse_media_probe, url, result.content_type, result.body, int(total) if total.isdigit() else None
        )
        draft.data.update({k: v for k, v in details.items() if v is not None})
