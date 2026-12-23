"""Password hashing with Argon2id. Each hash takes 64 MB, so a small pool bounds how many run at once."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

_hasher = PasswordHasher()
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="argon2")


@lru_cache(maxsize=1)
def _decoy() -> str:
    return _hasher.hash("no account has this password")


def _verify(stored: str | None, password: str) -> bool:
    # An unknown account gets checked against a decoy, so response time can't reveal which emails exist.
    decoy = _decoy()
    try:
        return _hasher.verify(stored or decoy, password) and stored is not None
    except (Argon2Error, InvalidHashError):
        return False


async def hash_password(password: str) -> str:
    return await asyncio.get_running_loop().run_in_executor(_pool, _hasher.hash, password)


async def verify_password(stored: str | None, password: str) -> bool:
    """Check a password. Pass None when there is no such account: same work, always False."""
    return await asyncio.get_running_loop().run_in_executor(_pool, _verify, stored, password)


def needs_rehash(stored: str) -> bool:
    return _hasher.check_needs_rehash(stored)
