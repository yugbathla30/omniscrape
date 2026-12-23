"""The limiter without Redis. tests/integration/test_net_redis.py runs the same rules over Redis."""

from __future__ import annotations

import asyncio
import time

import pytest

from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError
from omniscrape.net.ratelimit import DomainLimiter


async def run(limiter: DomainLimiter, count: int, *, delay=0.0, concurrency=9, hold=0.0, domain="a.test"):
    """Start `count` requests at once. Returns their start times and the highest number that ran together."""
    starts, active, peak = [], 0, 0

    async def one():
        nonlocal active, peak
        async with limiter.slot(domain, delay=delay, concurrency=concurrency):
            starts.append(time.monotonic())
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(hold)
            active -= 1

    await asyncio.gather(*(one() for _ in range(count)))
    return starts, peak


def gaps(starts):
    return [b - a for a, b in zip(starts, starts[1:], strict=False)]


async def test_spacing():
    limiter = DomainLimiter(min_delay=0.0, max_concurrency=9)
    starts, _ = await run(limiter, 5, delay=0.05)
    assert min(gaps(starts)) >= 0.049
    assert starts[-1] - starts[0] < 0.4


async def test_the_server_minimum_wins():
    starts, peak = await run(
        DomainLimiter(min_delay=0.04, max_concurrency=1), 4, delay=0, concurrency=9, hold=0.06
    )
    assert min(gaps(starts)) >= 0.06 and peak == 1


async def test_concurrency():
    _, peak = await run(DomainLimiter(min_delay=0, max_concurrency=9), 9, concurrency=3, hold=0.05)
    assert peak == 3


async def test_domains_do_not_wait_for_each_other():
    limiter = DomainLimiter(min_delay=5, max_concurrency=1)
    started = time.monotonic()
    await asyncio.gather(run(limiter, 1, domain="a.test"), run(limiter, 1, domain="b.test"))
    assert time.monotonic() - started < 0.1


async def test_cooldown_delays_everybody():
    limiter = DomainLimiter(min_delay=0, max_concurrency=9)
    await limiter.cooldown("a.test", 0.15)
    await limiter.cooldown("a.test", 0.01)  # never shortens
    started = time.monotonic()
    starts, _ = await run(limiter, 3)
    assert 0.14 <= min(starts) - started < 0.4


async def test_long_cooldowns_raise_instead_of_blocking():
    limiter = DomainLimiter(min_delay=0, max_concurrency=9)
    await limiter.cooldown("a.test", 60)
    with pytest.raises(FetchError) as caught:
        async with limiter.slot("a.test", delay=0, concurrency=1, max_wait=30):
            pytest.fail("must not start")
    assert caught.value.error_class is ErrorClass.RATE_LIMITED and 59 < caught.value.retry_after <= 60


async def test_errors_and_cancellation_free_the_place():
    limiter = DomainLimiter(min_delay=0, max_concurrency=1)
    with pytest.raises(ZeroDivisionError):
        async with limiter.slot("a.test", delay=0, concurrency=1):
            raise ZeroDivisionError

    async def hold():
        async with limiter.slot("a.test", delay=0, concurrency=1):
            await asyncio.sleep(10)

    holder, waiter = asyncio.create_task(hold()), asyncio.create_task(hold())
    await asyncio.sleep(0.02)
    waiter.cancel()
    holder.cancel()
    await asyncio.gather(holder, waiter, return_exceptions=True)
    async with asyncio.timeout(0.5):
        await run(limiter, 1)
    await limiter.aclose()


async def test_waiting_is_first_come_first_served():
    limiter = DomainLimiter(min_delay=0, max_concurrency=1)
    order = []

    async def one(i):
        async with limiter.slot("a.test", delay=0.005, concurrency=1):
            order.append(i)

    await asyncio.gather(*(one(i) for i in range(10)))
    assert order == list(range(10))


async def test_memory_is_bounded():
    limiter = DomainLimiter(min_delay=0, max_concurrency=1)
    for i in range(1500):
        await run(limiter, 1, domain=f"{i}.test")
    assert len(limiter._memory._domains) <= 1001
