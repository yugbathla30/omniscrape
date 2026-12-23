"""Scrapy as the crawl engine, with the frontier as its source of requests and SafeFetcher as its downloader.

Scrapy schedules requests, limits concurrency and runs callbacks. Everything it would normally do about redirects, retries,
robots.txt, cookies and politeness is switched off, because SafeFetcher does that with the same rules for every bot.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from scrapy import Request, Spider
from scrapy.core.downloader.handlers.base import BaseDownloadHandler
from scrapy.crawler import AsyncCrawlerRunner
from scrapy.http import Response
from scrapy.responsetypes import responsetypes
from scrapy.settings import Settings
from twisted.python.failure import Failure

from omniscrape.contracts import FetchResult
from omniscrape.db.models import CrawlTarget

if TYPE_CHECKING:
    from omniscrape.bots.discovery import DiscoveryBot

ACCEPT_PAGES = "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.5"


class SafeDownloadHandler(BaseDownloadHandler):
    """Hands every Scrapy request to SafeFetcher. No other code path opens a socket."""

    lazy = False

    async def download_request(self, request: Request) -> Response:
        spider = self.crawler.spider
        assert isinstance(spider, FrontierSpider)
        previous = request.meta.get("previous")
        result = await spider.bot.fetcher.fetch(
            request.url,
            accept=ACCEPT_PAGES,
            etag=previous.etag if previous else None,
            last_modified=previous.last_modified if previous else None,
        )
        request.meta["result"] = result
        # The body is already decompressed, so don't let Scrapy try again.
        headers = {
            k: v
            for k, v in result.headers.items()
            if k not in ("content-encoding", "transfer-encoding", "content-length")
        }
        cls = responsetypes.from_args(
            headers={"Content-Type": result.headers.get("content-type", "")},
            url=result.final_url,
            body=result.body[:5000],
        )
        return cls(url=result.final_url, status=result.status_code, headers=headers, body=result.body)


class FrontierSpider(Spider):
    """Pulls leased targets from the database and gives each response back to the bot."""

    name = "frontier"
    handle_httpstatus_all = True

    def __init__(self, bot: DiscoveryBot, **kwargs: Any):
        super().__init__(**kwargs)
        self.bot = bot
        self.in_flight = 0

    async def start(self) -> AsyncIterator[Request]:
        limit = self.bot.ctx.config.max_concurrency
        async for target in self.bot.targets(lambda: limit - self.in_flight):
            self.in_flight += 1
            previous = await self.bot.pages.previous(target)
            yield Request(
                target.url,
                callback=self.parse,
                errback=self.failed,
                dont_filter=True,
                meta={"target": target, "previous": previous},
            )

    async def parse(self, response: Response, **_: Any) -> None:
        target: CrawlTarget = response.meta["target"]
        result: FetchResult = response.meta["result"]
        previous = response.meta["previous"]
        try:
            await self.bot.process_with(target, lambda: self.bot.handle_result(target, result, previous))
        finally:
            self.in_flight -= 1

    async def failed(self, failure: Failure) -> None:
        target: CrawlTarget = failure.request.meta["target"]  # type: ignore[attr-defined]

        async def fail() -> None:
            raise failure.value  # type: ignore[misc]

        try:
            await self.bot.process_with(target, fail)
        finally:
            self.in_flight -= 1


def spider_settings(concurrency: int) -> Settings:
    off = dict.fromkeys(
        (
            "scrapy.downloadermiddlewares.offsite.OffsiteMiddleware",
            "scrapy.downloadermiddlewares.robotstxt.RobotsTxtMiddleware",
            "scrapy.downloadermiddlewares.httpauth.HttpAuthMiddleware",
            "scrapy.downloadermiddlewares.useragent.UserAgentMiddleware",
            "scrapy.downloadermiddlewares.retry.RetryMiddleware",
            "scrapy.downloadermiddlewares.redirect.MetaRefreshMiddleware",
            "scrapy.downloadermiddlewares.redirect.RedirectMiddleware",
            "scrapy.downloadermiddlewares.cookies.CookiesMiddleware",
            "scrapy.downloadermiddlewares.httpcompression.HttpCompressionMiddleware",
            "scrapy.downloadermiddlewares.httpproxy.HttpProxyMiddleware",
        )
    )
    return Settings(
        {
            "TWISTED_REACTOR_ENABLED": False,  # run on the bot's own asyncio loop
            "DOWNLOAD_HANDLERS": {
                "http": SafeDownloadHandler,
                "https": SafeDownloadHandler,
                "ftp": None,
                "s3": None,
                "file": None,
                "data": None,
            },
            "DOWNLOADER_MIDDLEWARES": off,
            "CONCURRENT_REQUESTS": concurrency,
            "CONCURRENT_REQUESTS_PER_DOMAIN": concurrency,
            "HTTPERROR_ALLOW_ALL": True,  # 304 is an answer too; real errors arrive as FetchError
            "DOWNLOAD_DELAY": 0,
            "ROBOTSTXT_OBEY": False,  # SafeFetcher obeys it, redirects included
            "TELNETCONSOLE_ENABLED": False,
            "LOG_ENABLED": False,
            "EXTENSIONS": {
                "scrapy.extensions.corestats.CoreStats": None,
                "scrapy.extensions.logstats.LogStats": None,
                "scrapy.extensions.memusage.MemoryUsage": None,
            },
        }
    )


async def crawl(bot: DiscoveryBot) -> None:
    logging.getLogger("scrapy").setLevel(logging.ERROR)
    runner = AsyncCrawlerRunner(spider_settings(bot.ctx.config.max_concurrency))
    task = runner.crawl(FrontierSpider, bot=bot)
    try:
        await task
    finally:
        if not task.done():
            await runner.stop()
