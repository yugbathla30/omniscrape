"""Limits and robots.txt shared through Redis, as between bot processes."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time

import pytest

from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError
from omniscrape.net.ratelimit import DomainLimiter
from omniscrape.net.robots import RobotsCache

pytestmark = pytest.mark.integration


def limiter(redis, **options) -> DomainLimiter:
    return DomainLimiter(redis, **({"min_delay": 0.0, "max_concurrency": 9} | options))


async def leases(redis, domain="a.test") -> int:
    return await redis.zcard(f"omni:limit:{{{domain}}}:leases")


async def run(limiters, count, *, delay=0.0, concurrency=9, hold=0.0):
    starts, active, peak = [], 0, 0

    async def one(which):
        nonlocal active, peak
        async with which.slot("a.test", delay=delay, concurrency=concurrency):
            starts.append(time.monotonic())
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(hold)
            active -= 1

    await asyncio.gather(*(one(limiters[i % len(limiters)]) for i in range(count)))
    return sorted(starts), peak


async def test_spacing_across_two_limiters(redis):
    starts, _ = await run([limiter(redis), limiter(redis)], 8, delay=0.05)
    # The pause is counted in Redis. The replies may take a moment longer for one request than for the next.
    assert min(b - a for a, b in zip(starts, starts[1:], strict=False)) >= 0.04
    assert starts[-1] - starts[0] >= 0.34


async def test_concurrency_across_two_limiters(redis):
    _, peak = await run([limiter(redis), limiter(redis, max_concurrency=3)], 12, concurrency=3, hold=0.04)
    assert peak == 3
    assert await leases(redis) == 0


async def test_cooldown_is_shared(redis):
    one, two = limiter(redis), limiter(redis)
    await one.cooldown("a.test", 0.2)
    await one.cooldown("a.test", 0.01)
    started = time.monotonic()
    starts, _ = await run([two], 1)
    assert 0.19 <= starts[0] - started < 0.6
    await one.cooldown("a.test", 90)
    with pytest.raises(FetchError) as caught:
        async with two.slot("a.test", delay=0, concurrency=1, max_wait=30):
            pytest.fail("must not start")
    assert caught.value.error_class is ErrorClass.RATE_LIMITED and 85 < caught.value.retry_after <= 90


async def test_leases_of_a_killed_process_expire(redis):
    """A process that dies while it holds the only place blocks the domain no longer than one lease."""
    script = f"""
import asyncio, os
from redis.asyncio import Redis
from omniscrape.net.ratelimit import DomainLimiter
async def main():
    limiter = DomainLimiter(Redis.from_url({redis_url(redis)!r}), min_delay=0, max_concurrency=1, lease_seconds=0.5)
    async with limiter.slot("a.test", delay=0, concurrency=1):
        os._exit(9)
asyncio.run(main())
"""
    result = await asyncio.to_thread(subprocess.run, [sys.executable, "-c", script])
    assert result.returncode == 9
    assert await leases(redis) == 1
    started = time.monotonic()
    async with asyncio.timeout(3):
        await run([limiter(redis)], 1, concurrency=1)
    assert time.monotonic() - started < 1


def redis_url(redis) -> str:
    options = redis.connection_pool.connection_kwargs
    return f"redis://{options.get('host', 'localhost')}:{options.get('port', 6379)}/{options.get('db', 0)}"


async def test_long_requests_keep_their_lease(redis):
    short = limiter(redis, lease_seconds=0.15)
    async with short.slot("a.test", delay=0, concurrency=1):
        await asyncio.sleep(0.4)
        verdict = await short._redis.acquire("a.test", "other", 0, 1)
        assert not verdict.granted
    assert await leases(redis) == 0


async def test_cancellation_never_leaks_a_place(redis):
    limit = limiter(redis)

    async def one():
        async with limit.slot("a.test", delay=0, concurrency=5):
            await asyncio.sleep(0.002)

    for round_ in range(60):
        tasks = [asyncio.create_task(one()) for _ in range(3)]
        await asyncio.sleep(round_ * 0.00005)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    await limit.aclose()
    assert await leases(redis) == 0


async def test_keys_do_not_stay_behind(redis):
    limit = limiter(redis, lease_seconds=1)
    await run([limit], 3, delay=0.01)
    await limit.cooldown("a.test", 1)
    async for key in redis.scan_iter("omni:limit:*"):
        assert 0 < await redis.pttl(key) <= 2000, key


async def test_limits_hold_locally_while_redis_is_down():
    from redis.asyncio import Redis

    broken = Redis.from_url("redis://127.0.0.1:1/0", retry=None)
    limit = limiter(broken)
    starts, peak = await run([limit], 4, delay=0.03, concurrency=1, hold=0.01)
    assert min(b - a for a, b in zip(starts, starts[1:], strict=False)) >= 0.029 and peak == 1
    await limit.cooldown("a.test", 0.1)
    started = time.monotonic()
    await run([limit], 1)
    assert time.monotonic() - started >= 0.09
    await broken.aclose()


async def test_robots_are_shared_between_processes(redis):
    loads = []

    async def load(url):
        loads.append(url)
        if "down" in url:
            raise FetchError("down", ErrorClass.CONNECTION)
        return (
            (503, "")
            if "busy" in url
            else (200, "User-agent: *\nDisallow: /x\nSitemap: https://a.test/s.xml\nCrawl-delay: 2")
        )

    first, second = (RobotsCache(load, user_agent="Omni/1", redis=redis) for _ in range(2))
    for cache in (first, second):
        rules = await cache.get("https://a.test/page")
        assert rules.found and not rules.allowed("https://a.test/x") and rules.crawl_delay == 2
        assert rules.sitemaps == ["https://a.test/s.xml"]
        assert not (await cache.get("https://busy.test/")).allowed("https://busy.test/")
    assert loads == ["https://a.test/robots.txt", "https://busy.test/robots.txt"]
    ttls = sorted([await redis.ttl(key) async for key in redis.scan_iter("omni:robots:*")])
    assert ttls[0] <= 60 and 3500 < ttls[1] <= 3600, "a broken file is looked at again soon"

    for cache in (first, second):
        assert (await cache.get("https://down.test/")).error is not None
    assert loads[2:] == ["https://down.test/robots.txt"] * 2, "this worker's network problems are its own"

    async for key in redis.scan_iter("omni:robots:*"):
        await redis.set(key, "garbage")
    third = RobotsCache(load, user_agent="Omni/1", redis=redis)
    assert (await third.get("https://a.test/")).found
