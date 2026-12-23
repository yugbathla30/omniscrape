"""Accounts from the command line: the way back in when registration is closed or a password is lost."""

import subprocess
import sys

from test_api_support import app_fixture, client_for  # noqa: F401

NEW = "another-long-password-2"


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "omniscrape.cli", *args], capture_output=True, text=True, timeout=60
    )


async def sign_in(app, email: str, password: str) -> int:
    async with client_for(app) as client:
        return (await client.post("/auth/login", json={"email": email, "password": password})).status_code


async def test_create_and_reset(app, db):
    made = cli("create-user", "Lena@Example.com", "--password", "a-long-password-1")
    assert made.returncode == 0, made.stderr
    assert await sign_in(app, "lena@example.com", "a-long-password-1") == 200

    again = cli("create-user", "lena@example.com", "--password", NEW)
    assert again.returncode == 1 and "already has an account" in again.stderr

    assert cli("reset-password", "lena@example.com", "--password", NEW).returncode == 0
    assert await sign_in(app, "lena@example.com", "a-long-password-1") == 401
    assert await sign_in(app, "lena@example.com", NEW) == 200

    unknown = cli("reset-password", "lenna@example.com", "--password", NEW)
    assert unknown.returncode == 1 and "lena@example.com" in unknown.stderr
    assert cli("reset-password", "lena@example.com", "--password", "short").returncode == 2
