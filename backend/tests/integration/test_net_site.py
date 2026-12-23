"""SafeFetcher against the bundled test site, whose /_stats show what really arrived."""

from __future__ import annotations

import asyncio
import json

import pytest

from omniscrape.config import get_settings
from omniscrape.contracts import AuthSpec
from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError, SsrfError
from omniscrape.net.fetcher import SafeFetcher
from omniscrape.net.urls import extract_links_fast

pytestmark = pytest.mark.integration


async def test_crawling_the_test_site(site, redis):
    async with SafeFetcher(get_settings(), redis=redis, crawl_delay=0.02, max_concurrency=2) as fetcher:
        fetcher.backoff_base = 0.02
        await fetcher.fetch(f"{site}/_reset", respect_robots=False)

        listing = await fetcher.fetch(f"{site}/jobs?page=1&utm_source=x")
        assert listing.content_type == "text/html" and listing.status_code == 200
        details = [url for url in extract_links_fast(listing.text, listing.final_url) if "/jobs/" in url]
        assert len(details) >= 9
        pages = await asyncio.gather(*(fetcher.fetch(url) for url in details))
        assert all(page.status_code == 200 for page in pages)
        again = await fetcher.fetch(details[0], etag=pages[0].headers["etag"])
        assert again.not_modified

        assert (await fetcher.fetch(f"{site}/flaky?key=net&fail=2")).attempts == 3
        assert (await fetcher.fetch(f"{site}/redirect?to=/jobs")).final_url == f"{site}/jobs"

        for path, expected in {
            "/private/secret": ErrorClass.ROBOTS_DISALLOWED,
            "/redirect?to=/private/secret": ErrorClass.ROBOTS_DISALLOWED,
            "/api/secure/orders": ErrorClass.AUTH_REQUIRED,
            "/status/404": ErrorClass.NOT_FOUND,
        }.items():
            with pytest.raises(FetchError) as caught:
                await fetcher.fetch(site + path)
            assert caught.value.error_class is expected, path
        with pytest.raises(SsrfError):
            await fetcher.fetch(f"{site}/redirect?to=http://169.254.169.254/latest/meta-data/")

        stats = json.loads((await fetcher.fetch(f"{site}/_stats", respect_robots=False)).body)
    assert "/private/secret" not in stats["hits"]
    assert stats["hits"]["/robots.txt"] == 1
    assert stats["max_concurrency"] <= 2


async def test_authorized_api(site):
    auth = AuthSpec("127.0.0.1", "bearer", "demo-token")
    async with SafeFetcher(get_settings(), auth=auth) as fetcher:
        result = await fetcher.fetch(f"{site}/api/secure/orders", accept="application/json")
    assert result.content_type == "application/json" and json.loads(result.body)
