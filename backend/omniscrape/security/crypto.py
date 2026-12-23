"""Encryption at rest for credentials: AES-256-GCM.

Stored form: b"omni1:" + key id (8 hex) + b":" + nonce (12 bytes) + ciphertext and tag. The key id tells "encrypted with another
key" apart from "damaged", and the header is authenticated along with the data.
"""

from __future__ import annotations

import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from omniscrape.security.keys import CREDENTIALS, derive_key

_VERSION = b"omni1:"
_HEADER_LENGTH = len(_VERSION) + 9
_NONCE_LENGTH = 12


class DecryptionError(Exception):
    """A stored secret cannot be read. The message is safe to show and says what to do."""


def _header(key: bytes) -> bytes:
    return _VERSION + hashlib.sha256(b"key-id" + key).hexdigest()[:8].encode() + b":"


def encrypt(value: bytes | str) -> bytes:
    key = derive_key(CREDENTIALS)
    header, nonce = _header(key), os.urandom(_NONCE_LENGTH)
    data = value.encode() if isinstance(value, str) else value
    return header + nonce + AESGCM(key).encrypt(nonce, data, header)


def decrypt(blob: bytes) -> str:
    key = derive_key(CREDENTIALS)
    header, body = bytes(blob[:_HEADER_LENGTH]), bytes(blob[_HEADER_LENGTH:])
    if not header.startswith(_VERSION):
        raise DecryptionError("The stored credential is not in a known format. Delete it and add it again.")
    if header != _header(key):
        raise DecryptionError(
            "The credential was saved with a different OMNI_SECRET_KEY. Restore that key, or delete the credential and add it again."
        )
    try:
        return AESGCM(key).decrypt(body[:_NONCE_LENGTH], body[_NONCE_LENGTH:], header).decode()
    except (InvalidTag, ValueError) as exc:
        raise DecryptionError("The stored credential is damaged. Delete it and add it again.") from exc
