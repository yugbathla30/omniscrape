"""robots.txt semantics (RFC 9309), caching and the override for owned domains."""

from __future__ import annotations

import asyncio

import pytest
from test_net_fetcher import failure, fetching, reply, serve, settings

from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError, SsrfError
from omniscrape.net.robots import MAX_ROBOTS_BYTES, RobotsCache, RobotsRules, product_token
from omniscrape.net.ssrf import SsrfGuard

AGENT = "OmniscrapeBot/0.1 (+https://example.com/bot)"


def rules(text: str, status: int = 200, agent: str = AGENT) -> RobotsRules:
    return RobotsRules.from_response(status, text, agent)


def test_groups_and_longest_match():
    parsed = rules(
        "User-agent: *\nDisallow: /\n\n"
        "User-agent: omniscrapebot\nCrawl-delay: 1.5\nDisallow: /private/\nAllow: /private/open$\nDisallow: /*.pdf$\n"
        "Sitemap: https://example.com/a.xml\nSitemap: https://example.com/a.xml\nSitemap: https://example.com/b.xml\n"
    )
    assert parsed.found and parsed.status_code == 200 and parsed.crawl_delay == 1.5
    assert parsed.sitemaps == ["https://example.com/a.xml", "https://example.com/b.xml"]
    for path, allowed in {
        "/": True,
        "/private/x": False,
        "/private/open": True,
        "/private/open/x": False,
        "/a.pdf": False,
        "/a.pdf?x": True,
        "/robots.txt": True,
    }.items():
        assert parsed.allowed(f"https://example.com{path}") is allowed, path


def test_the_comment_in_the_user_agent_is_not_our_name():
    assert product_token(AGENT) == "OmniscrapeBot"
    assert product_token("") == "*"
    assert rules("User-agent: bot\nDisallow: /").allowed("https://example.com/x")
    assert not rules("User-agent: OMNISCRAPEBOT\nDisallow: /").allowed("https://example.com/x")


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 302])
def test_missing_files_allow_everything(status):
    parsed = rules("", status)
    assert parsed.allowed("https://example.com/x") and not parsed.found and parsed.status_code == status


@pytest.mark.parametrize("status", [429, 500, 503])
def test_unavailable_files_allow_nothing(status):
    parsed = rules("User-agent: *\nAllow: /", status)
    assert not parsed.allowed("https://example.com/x") and not parsed.found
    assert parsed.allowed("https://example.com/robots.txt")


@pytest.mark.parametrize(
    "text", ["", "\ufeffnonsense\0", "<!doctype html><p>Disallow: /", "Disallow: /", "Crawl-delay: inf"]
)
def test_files_without_rules(text):
    parsed = rules(text)
    assert parsed.allowed("https://example.com/x") and parsed.crawl_delay is None


async def test_one_request_per_site_and_expiry():
    loads = []

    async def load(url: str) -> tuple[int, str]:
        loads.append(url)
        await asyncio.sleep(0.01)
        return 200, "User-agent: *\nDisallow: /x"

    cache = RobotsCache(load, user_agent=AGENT, ttl=0.05)
    found = await asyncio.gather(*(cache.get(f"https://example.com/{i}?q") for i in range(20)))
    assert loads == ["https://example.com/robots.txt"] and all(r is found[0] for r in found)
    await cache.get("http://example.com:8080/")
    assert loads[1:] == ["http://example.com:8080/robots.txt"], "rules belong to scheme, host and port"
    await asyncio.sleep(0.06)
    await cache.get("https://example.com/")
    assert len(loads) == 3


async def test_a_cancelled_caller_does_not_break_the_others():
    async def load(url: str) -> tuple[int, str]:
        await asyncio.sleep(0.03)
        return 404, ""

    cache = RobotsCache(load, user_agent=AGENT)
    first = asyncio.create_task(cache.get("https://example.com/"))
    second = asyncio.create_task(cache.get("https://example.com/"))
    await asyncio.sleep(0.01)
    first.cancel()
    assert (await second).allowed("https://example.com/")


async def test_unreachable_sites_disallow_and_say_why():
    async def load(url: str) -> tuple[int, str]:
        raise FetchError("down", ErrorClass.CONNECTION)

    found = await RobotsCache(load, user_agent=AGENT).get("https://example.com/")
    assert not found.allowed("https://example.com/x") and found.error.error_class is ErrorClass.CONNECTION


# --------------------------------------------------------------------------- through SafeFetcher


async def test_the_fetcher_obeys():
    async def handler(request, writer):
        if request.target == "/robots.txt":
            return reply(
                200,
                b"User-agent: *\nDisallow: /private/\nCrawl-delay: 0.15\nSitemap: https://site.test/s.xml",
            )
        return reply(200)

    async with serve(handler) as server, fetching() as fetcher:
        error = await failure(fetcher.fetch(server.url("/private/x")))
        assert error.error_class is ErrorClass.ROBOTS_DISALLOWED
        found = await fetcher.robots_for(server.url("/a"))
        assert found.sitemaps == ["https://site.test/s.xml"] and not found.allowed(server.url("/private/x"))
        await fetcher.fetch(server.url("/a"))
        await fetcher.fetch(server.url("/b"))
        assert (await fetcher.fetch(server.url("/private/x"), respect_robots=False)).status_code == 200
    assert server.paths == ["/a", "/b", "/private/x"]
    a, b = (r.at for r in server.requests if r.target in ("/a", "/b"))
    assert b - a >= 0.145, "the crawl delay of robots.txt counts"
    assert [r.target for r in server.requests].count("/robots.txt") == 1


async def test_a_broken_robots_file_stops_the_site():
    async def handler(request, writer):
        return reply(500) if request.target == "/robots.txt" else reply(200)

    async with serve(handler) as server, fetching() as fetcher:
        error = await failure(fetcher.fetch(server.url("/a")))
        assert error.error_class is ErrorClass.ROBOTS_DISALLOWED and "500" in error.message
    assert not server.paths


async def test_robots_redirects():
    async def handler(request, writer):
        if request.headers["host"].startswith("www."):
            return reply(200, b"User-agent: *\nDisallow: /x")
        if request.headers["host"].startswith("api."):
            return reply(302, location="/robots.txt")
        return reply(301, location=server.url("/robots.txt", host="www.site.test"))

    async with serve(handler) as server, fetching(scope=lambda url: "//site.test" in url) as fetcher:
        assert not (await fetcher.robots_for(server.url("/"))).allowed(server.url("/x"))
        looping = await fetcher.robots_for(server.url("/", host="api.site.test"))
        assert looping.allowed(server.url("/x", host="api.site.test")), "too many redirects count as missing"


async def test_robots_go_through_the_guard():
    async def handler(request, writer):
        if request.target == "/robots.txt":
            return reply(302, location=f"http://127.0.0.1:{server.port}/secret")
        return reply(200)

    async def loopback(host: str, port: int) -> list[str]:
        return ["127.0.0.1"]

    async with serve(handler) as server, fetching(SsrfGuard(["site.test"], resolver=loopback)) as fetcher:
        with pytest.raises(SsrfError):
            await fetcher.fetch(server.url("/a"))
        with pytest.raises(SsrfError):
            await fetcher.robots_for("http://127.0.0.1/")
    assert not server.paths


async def test_huge_files_are_cut():
    async def handler(request, writer):
        if request.target == "/robots.txt":
            writer.write(b"HTTP/1.1 200 X\r\n\r\nUser-agent: *\nDisallow: /early\n")
            filler = b"# filler\n" * 10_000
            for _ in range(MAX_ROBOTS_BYTES // len(filler) + 1):
                writer.write(filler)
            writer.write(b"Disallow: /late\n")
            await writer.drain()
            return None
        return reply(200)

    async with serve(handler) as server, fetching() as fetcher:
        found = await fetcher.robots_for(server.url("/"))
    assert not found.allowed(server.url("/early")) and found.allowed(server.url("/late"))


async def test_owned_domains_can_be_exempt():
    async def handler(request, writer):
        if request.target == "/robots.txt":
            return reply(
                200, b"User-agent: *\nDisallow: /\nCrawl-delay: 60\nSitemap: https://site.test/s.xml"
            )
        return reply(200)

    config = settings(robots_override_domains=["site.test"])
    async with serve(handler) as server, fetching(config=config) as fetcher:
        assert (await fetcher.fetch(server.url("/a", host="api.site.test"))).status_code == 200
        found = await fetcher.robots_for(server.url("/"))
        assert found.allowed(server.url("/a")) and found.crawl_delay is None and found.sitemaps
        error = await failure(fetcher.fetch(server.url("/a", host="notsite.test")))
        assert error.error_class is ErrorClass.ROBOTS_DISALLOWED
