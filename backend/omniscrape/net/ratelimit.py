"""Politeness limits per registrable domain, shared by every worker through Redis.

Three rules decide when a request may start: the pause that the previous request asked for is over, fewer than the allowed
number of requests are in flight, and the domain isn't cooling down after a 429. One Lua script checks and books all three,
so workers can't race each other. Requests in flight are leases that expire unless renewed, so a killed process frees its
places by itself.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
import uuid
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakValueDictionary

from redis.exceptions import RedisError

from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError

log = logging.getLogger(__name__)

MAX_COOLDOWN_SECONDS = 3600.0
MAX_DELAY_SECONDS = 3600.0
_POLL_SECONDS = 0.05

# Times are Redis server time in milliseconds, so clock differences between machines don't matter.
_NOW = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
"""

# KEYS: leases, next start, cooldown. ARGV: token, delay ms, concurrency, lease ms.
# Returns {granted, wait ms (-1: until a place is free), cooldown ms}.
_ACQUIRE = (
    _NOW
    + """
local cooldown = tonumber(redis.call('GET', KEYS[3]) or 0) - now
if cooldown > 0 then return {0, cooldown, cooldown} end
local pause = tonumber(redis.call('GET', KEYS[2]) or 0) - now
if pause > 0 then return {0, pause, 0} end
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then return {0, -1, 0} end
local delay, lease = tonumber(ARGV[2]), tonumber(ARGV[4])
redis.call('ZADD', KEYS[1], now + lease, ARGV[1])
redis.call('PEXPIRE', KEYS[1], lease * 2)
if delay > 0 then redis.call('SET', KEYS[2], string.format('%.0f', now + delay), 'PX', delay) end
return {1, 0, 0}
"""
)

# KEYS: leases. ARGV: token, lease ms. Never revives a lease that has expired: its place may be taken.
_RENEW = (
    _NOW
    + """
if not redis.call('ZSCORE', KEYS[1], ARGV[1]) then return 0 end
redis.call('ZADD', KEYS[1], now + ARGV[2], ARGV[1])
redis.call('PEXPIRE', KEYS[1], ARGV[2] * 2)
return 1
"""
)

# KEYS: cooldown. ARGV: ms. Only ever extends.
_COOLDOWN = (
    _NOW
    + """
local ends = now + ARGV[1]
if ends > tonumber(redis.call('GET', KEYS[1]) or 0) then
  redis.call('SET', KEYS[1], string.format('%.0f', ends), 'PX', ARGV[1])
end
return 1
"""
)


@dataclass(slots=True)
class _Verdict:
    granted: bool
    wait: float | None = None  # seconds, None: until a place is free
    cooldown: float = 0.0


class _Memory:
    """The same rules for a single process. Leases don't expire here: they can't outlive the process that holds them."""

    @dataclass(slots=True)
    class _Domain:
        next_start: float = 0.0
        cooldown_until: float = 0.0
        leases: set[str] = field(default_factory=set)

    def __init__(self) -> None:
        self._domains: dict[str, _Memory._Domain] = {}

    def _get(self, domain: str) -> _Domain:
        if len(self._domains) > 1000:
            now = time.monotonic()
            self._domains = {
                k: v
                for k, v in self._domains.items()
                if v.leases or max(v.next_start, v.cooldown_until) > now
            }
        return self._domains.setdefault(domain, self._Domain())

    async def acquire(self, domain: str, token: str, delay: float, concurrency: int) -> _Verdict:
        state, now = self._get(domain), time.monotonic()
        if state.cooldown_until > now:
            return _Verdict(False, state.cooldown_until - now, state.cooldown_until - now)
        if state.next_start > now:
            return _Verdict(False, state.next_start - now)
        if len(state.leases) >= concurrency:
            return _Verdict(False)
        state.leases.add(token)
        state.next_start = now + delay
        return _Verdict(True)

    async def renew(self, domain: str, token: str) -> None:
        pass

    async def release(self, domain: str, token: str) -> None:
        self._get(domain).leases.discard(token)

    async def cooldown(self, domain: str, seconds: float) -> None:
        state = self._get(domain)
        state.cooldown_until = max(state.cooldown_until, time.monotonic() + seconds)


class _Redis:
    def __init__(self, redis: Any, lease_seconds: float):
        self._lease_ms = max(1, round(lease_seconds * 1000))
        self._client = redis
        self._acquire = redis.register_script(_ACQUIRE)
        self._renew = redis.register_script(_RENEW)
        self._cooldown = redis.register_script(_COOLDOWN)

    @staticmethod
    def _keys(domain: str) -> tuple[str, str, str]:
        prefix = f"omni:limit:{{{domain}}}"  # the braces keep one domain's keys on one cluster node
        return f"{prefix}:leases", f"{prefix}:next", f"{prefix}:cooldown"

    async def acquire(self, domain: str, token: str, delay: float, concurrency: int) -> _Verdict:
        granted, wait, cooldown = await self._acquire(
            keys=self._keys(domain), args=[token, round(delay * 1000), concurrency, self._lease_ms]
        )
        return _Verdict(bool(granted), None if wait < 0 else wait / 1000, cooldown / 1000)

    async def renew(self, domain: str, token: str) -> None:
        await self._renew(keys=self._keys(domain)[:1], args=[token, self._lease_ms])

    async def release(self, domain: str, token: str) -> None:
        await self._client.zrem(self._keys(domain)[0], token)

    async def cooldown(self, domain: str, seconds: float) -> None:
        await self._cooldown(keys=self._keys(domain)[2:], args=[max(1, round(seconds * 1000))])


class DomainLimiter:
    """Without Redis, or while Redis is unreachable, the limits hold within this limiter only."""

    def __init__(
        self,
        redis: Any = None,
        *,
        min_delay: float,
        max_concurrency: int,
        lease_seconds: float = 30.0,
    ):
        self._min_delay = min_delay
        self._max_concurrency = max_concurrency
        self._lease_seconds = lease_seconds
        self._memory = _Memory()
        self._redis = _Redis(redis, lease_seconds) if redis is not None else None
        # One waiter per domain asks at a time. That keeps the order within a process and the load on Redis low.
        self._queues: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._background: set[asyncio.Task[Any]] = set()
        self._warned_at = -60.0

    @asynccontextmanager
    async def slot(
        self, domain: str, *, delay: float, concurrency: int, max_wait: float | None = None
    ) -> AsyncIterator[None]:
        """Wait for permission to start one request and hold a place while it runs.

        The delay is the time until anyone may start the next request to this domain. With max_wait, a cool-down that lasts
        longer raises RATE_LIMITED with retry_after instead of blocking the caller for that long.
        """
        delay = min(max(delay, self._min_delay), MAX_DELAY_SECONDS)
        concurrency = max(1, min(concurrency, self._max_concurrency))
        token = uuid.uuid4().hex
        pending: list[asyncio.Task[Any]] = []
        renewal: asyncio.Task[None] | None = None
        try:
            queue = self._queues.setdefault(domain, asyncio.Lock())
            async with queue:
                await self._wait_for_grant(domain, token, delay, concurrency, max_wait, pending)
            if self._redis is not None:
                renewal = asyncio.create_task(self._keep_alive(domain, token))
            yield
        finally:
            if renewal is not None:
                renewal.cancel()
            # Released even when nothing was granted as far as we know: a cancelled acquire may still have succeeded.
            await self._finish(self._release(domain, token, pending))

    async def cooldown(self, domain: str, seconds: float) -> None:
        """Nobody starts a request to this domain for a while. Used after a 429 or 503 with Retry-After."""
        seconds = min(seconds, MAX_COOLDOWN_SECONDS)
        if seconds <= 0:
            return
        await self._memory.cooldown(domain, seconds)
        if self._redis is not None:
            try:
                await self._redis.cooldown(domain, seconds)
            except (RedisError, OSError) as exc:
                self._warn(exc)

    async def aclose(self) -> None:
        """Wait for releases that outlived a cancelled caller."""
        while self._background:
            await asyncio.wait(set(self._background))

    async def _wait_for_grant(
        self,
        domain: str,
        token: str,
        delay: float,
        concurrency: int,
        max_wait: float | None,
        pending: list[asyncio.Task[Any]],
    ) -> None:
        polls = 0
        while True:
            verdict = await self._finish(self._ask(domain, token, delay, concurrency), pending)
            if verdict.granted:
                return
            if max_wait is not None and verdict.cooldown > max_wait:
                raise FetchError(
                    f"{domain} asked for a break of {verdict.cooldown:.0f} more seconds",
                    ErrorClass.RATE_LIMITED,
                    retry_after=verdict.cooldown,
                )
            if verdict.wait is None:
                polls += 1
                wait = _POLL_SECONDS * min(polls, 5)
            else:
                # At most a few seconds at a time, because a cool-down can start while waiting. The jitter keeps processes
                # that wait for the same moment from asking at the same moment.
                wait = min(verdict.wait, 5.0) + 0.002
            await asyncio.sleep(wait * random.uniform(1.0, 1.1))

    async def _ask(self, domain: str, token: str, delay: float, concurrency: int) -> _Verdict:
        if self._redis is not None:
            try:
                return await self._redis.acquire(domain, token, delay, concurrency)
            except (RedisError, OSError) as exc:
                self._warn(exc)
        return await self._memory.acquire(domain, token, delay, concurrency)

    async def _release(self, domain: str, token: str, pending: list[asyncio.Task[Any]]) -> None:
        # An acquire that is still in flight has to land first, or it would book a place after this release.
        if pending:
            await asyncio.wait(pending)
        await self._memory.release(domain, token)
        if self._redis is not None:
            try:
                await self._redis.release(domain, token)
            except (RedisError, OSError) as exc:
                self._warn(exc)  # the lease expires by itself

    async def _keep_alive(self, domain: str, token: str) -> None:
        assert self._redis is not None
        while True:
            await asyncio.sleep(self._lease_seconds / 3)
            try:
                await self._redis.renew(domain, token)
            except (RedisError, OSError) as exc:
                self._warn(exc)

    async def _finish[T](
        self, work: Coroutine[Any, Any, T], track: list[asyncio.Task[Any]] | None = None
    ) -> T:
        """Run to the end even when the caller is cancelled. Tasks in flight are kept in `track`."""
        task = asyncio.create_task(work)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        if track is not None:
            track[:] = [task]
        return await asyncio.shield(task)

    def _warn(self, exc: Exception) -> None:
        if time.monotonic() - self._warned_at > 60:
            self._warned_at = time.monotonic()
            log.warning("Redis failed, rate limits only hold within this process for now: %s", exc)
