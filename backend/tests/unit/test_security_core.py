from __future__ import annotations

import time
import uuid

import jwt
import pytest
from pydantic import SecretStr

from omniscrape.config import get_settings
from omniscrape.db.models import User
from omniscrape.security import crypto, tokens
from omniscrape.security.keys import CREDENTIALS, SESSION, derive_key
from omniscrape.security.passwords import hash_password, needs_rehash, verify_password


def use_key(monkeypatch: pytest.MonkeyPatch, secret: str) -> None:
    monkeypatch.setattr(get_settings(), "secret_key", SecretStr(secret))


def test_keys_differ_by_purpose_and_secret(monkeypatch):
    session, credentials = derive_key(SESSION), derive_key(CREDENTIALS)
    assert len(session) == 32 and session != credentials
    assert get_settings().secret_key.get_secret_value().encode() not in (session, credentials)
    use_key(monkeypatch, "another-secret-key-that-is-long-enough-00")
    assert derive_key(SESSION) != session


def test_encryption_round_trip():
    for value in ("user:pässword", b"token", ""):
        blob = crypto.encrypt(value)
        assert crypto.decrypt(blob) == (value if isinstance(value, str) else value.decode())
        assert not value or (value.encode() if isinstance(value, str) else value) not in blob
    assert crypto.encrypt("same") != crypto.encrypt("same")


def test_decryption_says_what_is_wrong(monkeypatch):
    blob = crypto.encrypt("secret")
    for damaged in (blob[:-1] + bytes([blob[-1] ^ 1]), blob[:20], blob[:15]):
        with pytest.raises(crypto.DecryptionError, match="damaged"):
            crypto.decrypt(damaged)
    for unknown in (b"", b"plain text", b"omni2" + blob[5:]):
        with pytest.raises(crypto.DecryptionError, match="known format"):
            crypto.decrypt(unknown)
    use_key(monkeypatch, "another-secret-key-that-is-long-enough-00")
    with pytest.raises(crypto.DecryptionError, match="different OMNI_SECRET_KEY"):
        crypto.decrypt(blob)


async def test_passwords():
    stored = await hash_password("correct horse")
    assert stored.startswith("$argon2id$") and not needs_rehash(stored)
    assert await verify_password(stored, "correct horse") is True
    assert await verify_password(stored, "wrong") is False
    assert await verify_password("not a hash", "wrong") is False
    assert await verify_password(None, "no account has this password") is False


async def test_an_unknown_account_takes_as_long_as_a_wrong_password():
    stored = await hash_password("correct horse")
    await verify_password(None, "warm up")

    async def fastest(account: str | None) -> float:
        timings = []
        for _ in range(5):
            started = time.perf_counter()
            await verify_password(account, "wrong")
            timings.append(time.perf_counter() - started)
        return min(timings)

    known, unknown = await fastest(stored), await fastest(None)
    assert 0.5 < known / unknown < 2


@pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")
def test_tokens(monkeypatch):
    user = User(id=uuid.uuid4(), token_version=3)
    token, lifetime = tokens.issue_token(user)
    read = tokens.read_token(token)
    assert read and (read.user_id, read.version, lifetime) == (user.id, 3, 24 * 3600)
    assert 0 < read.seconds_left <= lifetime

    good = {"sub": str(user.id), "ver": 3, "jti": "x", "aud": "omniscrape", "exp": int(time.time()) + 60}
    key = derive_key(SESSION)
    assert tokens.read_token(jwt.encode(good, key, algorithm="HS256"))
    refused = [
        jwt.encode(good | {"exp": int(time.time()) - 1}, key, algorithm="HS256"),
        jwt.encode(good | {"aud": "other"}, key, algorithm="HS256"),
        jwt.encode(good | {"sub": "me"}, key, algorithm="HS256"),
        jwt.encode({name: value for name, value in good.items() if name != "exp"}, key, algorithm="HS256"),
        jwt.encode(good, derive_key(CREDENTIALS), algorithm="HS256"),
        jwt.encode(good, get_settings().secret_key.get_secret_value().encode(), algorithm="HS256"),
        jwt.encode(good, key, algorithm="HS512"),
        jwt.encode(good, None, algorithm="none"),
        "",
        "a.b.c",
    ]
    for forged in refused:
        assert tokens.read_token(forged) is None
    use_key(monkeypatch, "another-secret-key-that-is-long-enough-00")
    assert tokens.read_token(token) is None
