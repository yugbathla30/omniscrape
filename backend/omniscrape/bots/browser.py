from __future__ import annotations

from omniscrape.bots.base import Bot
from omniscrape.bots.registry import register
from omniscrape.db.models import CrawlTarget
from omniscrape.engine.browser import BrowserSession
from omniscrape.engine.pages import Fetched, PageProcessor, llm_budget
from omniscrape.enums import ErrorClass, TargetKind
from omniscrape.errors import FetchError
from omniscrape.llm.base import get_provider
from omniscrape.llm.extract import LLMExtractor
from omniscrape.net.ratelimit import DomainLimiter
from omniscrape.net.urls import registrable_domain


@register(
    type="browser",
    label="Browser",
    description="Opens pages in Chromium when they need JavaScript, scrolls through endless lists and spots the data calls behind them",
    consumes=(TargetKind.RENDER,),
    uses_network=True,
    needs_browser=True,
    order=20,
)
class BrowserBot(Bot):
    concurrency = 2  # each page costs a few hundred MB

    async def setup(self) -> None:
        ctx = self.ctx
        self.concurrency = min(BrowserBot.concurrency, ctx.config.max_concurrency)  # type: ignore[misc]
        self.fetcher = ctx.fetcher()  # for robots.txt
        self.limiter = DomainLimiter(
            ctx.redis,
            min_delay=ctx.settings.min_crawl_delay_seconds,
            max_concurrency=ctx.settings.max_domain_concurrency,
        )
        self.provider = get_provider(ctx.settings)
        self.pages = PageProcessor(
            ctx,
            LLMExtractor(self.provider, ctx.settings, take_call=lambda: llm_budget(ctx))
            if self.provider
            else None,
        )
        self.browser = BrowserSession(ctx.settings)
        try:
            await self.browser.start()
        except Exception as exc:
            raise RuntimeError(
                f"Chromium could not start: {str(exc).splitlines()[0]}. Run `playwright install chromium` or set OMNI_BROWSER_EXECUTABLE"
            ) from exc

    async def close(self) -> None:
        for name in ("browser", "fetcher"):
            if resource := getattr(self, name, None):
                await (resource.close() if name == "browser" else resource.aclose())
        if getattr(self, "provider", None):
            await self.provider.aclose()

    async def handle(self, target: CrawlTarget) -> None:
        ctx = self.ctx
        ctx.current_task = f"Opening {target.url}"
        rules = await self.fetcher.robots_for(target.url)
        if not rules.allowed(target.url):
            raise FetchError(
                "robots.txt does not allow this page", ErrorClass.ROBOTS_DISALLOWED, url=target.url
            )
        delay = max(ctx.config.crawl_delay_seconds, rules.crawl_delay or 0)
        async with self.limiter.slot(
            registrable_domain(target.url), delay=delay, concurrency=ctx.config.max_concurrency
        ):
            rendered = await self.browser.render(
                target.url,
                timeout=ctx.config.page_timeout_seconds,
                max_scrolls=ctx.config.max_scrolls,
                stop=ctx.control.event,
            )
        ctx.counters.bytes += rendered.bytes_received
        if not ctx.scope.in_domain(rendered.final_url):
            raise FetchError(
                f"The page led outside the allowed domains, to {rendered.final_url}",
                ErrorClass.OUT_OF_SCOPE,
                url=target.url,
            )
        final_rules = await self.fetcher.robots_for(rendered.final_url)
        if not final_rules.allowed(rendered.final_url):
            raise FetchError(
                "The page led to an address that robots.txt does not allow",
                ErrorClass.ROBOTS_DISALLOWED,
                url=target.url,
            )
        if rendered.scrolls:
            ctx.log(
                "info",
                "page.scrolled",
                f"Loaded more content {rendered.scrolls} times on {target.url}",
                url=target.url,
            )
        page = Fetched(
            target.url,
            rendered.final_url,
            rendered.status_code,
            rendered.headers,
            rendered.html,
            "text/html",
            len(rendered.html),
            rendered.elapsed_ms,
            "browser",
            rendered.api_calls,
            {"scrolls": rendered.scrolls, "api_calls": rendered.api_calls},
        )
        await self.pages.process(target, page, await self.pages.previous(target))
