from __future__ import annotations

from redis.asyncio import Redis

from omniscrape.config import get_settings

_client: Redis | None = None


def get_redis() -> Redis:
    """One async client per process."""
    global _client
    if _client is None:
        _client = Redis.from_url(get_settings().redis_url, health_check_interval=30, socket_connect_timeout=5)
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
    _client = None
