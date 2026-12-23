"""Separate keys for separate jobs, all derived from OMNI_SECRET_KEY, so one leaking never exposes another."""

from __future__ import annotations

from functools import lru_cache

from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from omniscrape.config import get_settings

SESSION = "session-signing/v1"
CREDENTIALS = "credential-encryption/v1"


@lru_cache(maxsize=16)
def _derive(secret: str, purpose: str) -> bytes:
    return HKDF(algorithm=SHA256(), length=32, salt=b"omniscrape", info=purpose.encode()).derive(
        secret.encode()
    )


def derive_key(purpose: str) -> bytes:
    """32 bytes for one purpose. The same secret and purpose always give the same key."""
    return _derive(get_settings().secret_key.get_secret_value(), purpose)
