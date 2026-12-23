"""Slows down password guessing. Counts live in Redis, so every API process shares them."""

from __future__ import annotations

import hashlib
import ipaddress

from fastapi import HTTPException, Request

from omniscrape.orchestration.redis import get_redis
from omniscrape.security.audit import client_ip

WINDOW_SECONDS = 15 * 60
ATTEMPTS_PER_ACCOUNT = 10  # one address guessing at one account
ATTEMPTS_PER_ADDRESS = 100  # one address trying many accounts
# Only give an attempt back while the counter still exists; a plain DECR would create one that never expires.
_GIVE_BACK = "if redis.call('exists', KEYS[1]) == 1 then return redis.call('decr', KEYS[1]) end return 0"


def _network(ip: str) -> str:
    """One household or server often has a whole IPv6 /64, so count that as one address."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(address, ipaddress.IPv4Address):
        return ip
    return str(address.ipv4_mapped or ipaddress.ip_network((address, 64), strict=False))


class LoginAttempt:
    """Counted before the password is checked, so a burst of parallel guesses can't slip through."""

    def __init__(self, request: Request, email: str):
        address = _network(client_ip(request) or "unknown")
        account = hashlib.sha256(f"{address}|{email}".encode()).hexdigest()[:32]
        self.account_key, self.address_key = f"omni:login:account:{account}", f"omni:login:address:{address}"

    async def begin(self) -> None:
        """Raise 429 when there were too many recent failures."""
        waits = []
        for key, limit in (
            (self.account_key, ATTEMPTS_PER_ACCOUNT),
            (self.address_key, ATTEMPTS_PER_ADDRESS),
        ):
            async with get_redis().pipeline(transaction=True) as pipe:
                pipe.set(key, 0, ex=WINDOW_SECONDS, nx=True)
                pipe.incr(key)
                pipe.ttl(key)
                _, count, ttl = await pipe.execute()
            if count > limit:
                waits.append(max(ttl, 1))
        if waits:
            minutes = -(-max(waits) // 60)
            raise HTTPException(
                429,
                f"Too many sign-in attempts. Try again in {minutes} minute{'s' if minutes > 1 else ''}.",
                headers={"Retry-After": str(max(waits))},
            )

    async def succeeded(self) -> None:
        redis = get_redis()
        await redis.delete(self.account_key)
        await redis.eval(_GIVE_BACK, 1, self.address_key)
