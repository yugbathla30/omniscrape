"""robots.txt by RFC 9309: missing files allow everything, unreachable ones allow nothing."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

from protego import Protego
from redis.exceptions import RedisError

from omniscrape.errors import FetchError
from omniscrape.net.urls import url_hash

log = logging.getLogger(__name__)

MAX_ROBOTS_BYTES = 500 * 1024
CACHE_SECONDS = 3600
# These stop the crawl of a site, so look again soon: after a server error, and after no answer at all.
UNAVAILABLE_CACHE_SECONDS = 60
UNREACHABLE_CACHE_SECONDS = 15
_MEMORY_ENTRIES = 512


@dataclass
class RobotsRules:
    """What one site's robots.txt says about our user agent."""

    found: bool
    status_code: int | None
    crawl_delay: float | None = None
    sitemaps: list[str] = field(default_factory=list)
    # Answer when there is no file to ask.
    default_allowed: bool = True
    user_agent: str = field(default="*", repr=False)
    parser: Protego | None = field(default=None, repr=False, compare=False)
    # Why the file could not be fetched, when the site didn't even answer.
    error: FetchError | None = field(default=None, repr=False, compare=False)

    def allowed(self, url: str) -> bool:
        if self.parser is None or not self.default_allowed:
            return self.default_allowed or urlsplit(url).path == "/robots.txt"
        return self.parser.can_fetch(url, self.user_agent)

    @classmethod
    def from_response(cls, status_code: int, text: str, user_agent: str) -> RobotsRules:
        """Rules for any status. 429 counts as unreachable: it says "not now", not "there are no rules"."""
        if status_code == 429 or status_code >= 500:
            return cls(found=False, status_code=status_code, default_allowed=False)
        # A page of HTML is a "not found" page with the wrong status.
        if not 200 <= status_code < 300 or text.lstrip()[:1] == "<":
            return cls(found=False, status_code=status_code)
        parser = Protego.parse(text)
        token = product_token(user_agent)
        return cls(
            found=True,
            status_code=status_code,
            crawl_delay=parser.crawl_delay(token),
            sitemaps=list(dict.fromkeys(parser.sitemaps)),
            user_agent=token,
            parser=parser,
        )

    @classmethod
    def unreachable(cls, error: FetchError) -> RobotsRules:
        return cls(found=False, status_code=error.status_code, default_allowed=False, error=error)

    def overridden(self) -> RobotsRules:
        """For domains the operator owns: sitemaps stay useful, rules don't apply."""
        return RobotsRules(self.found, self.status_code, None, self.sitemaps)


def product_token(user_agent: str) -> str:
    """The name that robots.txt groups are matched against: "OmniscrapeBot/0.1 (+https://...)" -> "OmniscrapeBot".

    Matching the full string would also match groups named after words in the comment, such as "bot".
    """
    return user_agent.split("/")[0].split(" ")[0].strip() or "*"


# Fetches a robots.txt and returns (status, text). Raises FetchError when the site didn't answer.
RobotsLoader = Callable[[str], Awaitable[tuple[int, str]]]


class RobotsCache:
    """Per process, and shared through Redis when given. One request per site, however many callers wait for it."""

    def __init__(self, load: RobotsLoader, *, user_agent: str, redis: Any = None, ttl: float = CACHE_SECONDS):
        self._load = load
        self._user_agent = user_agent
        self._redis = redis
        self._ttl = ttl
        self._memory: OrderedDict[str, tuple[float, RobotsRules]] = OrderedDict()
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def get(self, url: str) -> RobotsRules:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if (rules := self._remembered(origin)) is not None:
            return rules
        lock = self._locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if (rules := self._remembered(origin)) is not None:
                return rules
            rules, ttl = await self._from_redis(origin) or await self._fetch(origin)
            self._memory[origin] = (time.monotonic() + ttl, rules)
            while len(self._memory) > _MEMORY_ENTRIES:
                self._memory.popitem(last=False)
            return rules

    def _remembered(self, origin: str) -> RobotsRules | None:
        entry = self._memory.get(origin)
        return entry[1] if entry and entry[0] > time.monotonic() else None

    async def _fetch(self, origin: str) -> tuple[RobotsRules, float]:
        try:
            status, text = await self._load(f"{origin}/robots.txt")
        except FetchError as exc:
            # Not shared through Redis: the cause can be this worker's own network.
            return RobotsRules.unreachable(exc), min(self._ttl, UNREACHABLE_CACHE_SECONDS)
        rules = await self._parse(status, text)
        ttl = self._ttl if rules.default_allowed else min(self._ttl, UNAVAILABLE_CACHE_SECONDS)
        await self._to_redis(origin, status, text if rules.found else "", ttl)
        return rules, ttl

    async def _parse(self, status: int, text: str) -> RobotsRules:
        if len(text) < 50_000:
            return RobotsRules.from_response(status, text, self._user_agent)
        return await asyncio.to_thread(RobotsRules.from_response, status, text, self._user_agent)

    @staticmethod
    def _key(origin: str) -> str:
        return f"omni:robots:{url_hash(origin)}"

    async def _from_redis(self, origin: str) -> tuple[RobotsRules, float] | None:
        if self._redis is None:
            return None
        try:
            async with self._redis.pipeline(transaction=False) as pipe:
                value, ttl_ms = await pipe.get(self._key(origin)).pttl(self._key(origin)).execute()
            if value is None:
                return None
            entry = json.loads(value)
            rules = await self._parse(int(entry["status"]), str(entry["text"]))
        except (RedisError, OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("Could not read robots.txt for %s from Redis: %s", origin, exc)
            return None
        return rules, max(1.0, ttl_ms / 1000)

    async def _to_redis(self, origin: str, status: int, text: str, ttl: float) -> None:
        if self._redis is None:
            return
        try:
            value = json.dumps({"status": status, "text": text})
            await self._redis.set(self._key(origin), value, px=max(1, round(ttl * 1000)))
        except (RedisError, OSError) as exc:
            log.warning("Could not store robots.txt for %s in Redis: %s", origin, exc)
