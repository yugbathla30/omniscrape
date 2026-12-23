from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select, update
from test_api_support import (
    MISSING,
    ORIGIN,
    Account,
    admin_fixture,  # noqa: F401
    anna_fixture,  # noqa: F401
    app_fixture,  # noqa: F401
    ben_fixture,  # noqa: F401
    client_for,
)

from omniscrape.api.deps import SESSION_COOKIE
from omniscrape.api.throttle import ATTEMPTS_PER_ACCOUNT
from omniscrape.config import get_settings
from omniscrape.db.models import AuditLog, User
from omniscrape.security.tokens import issue_token

pytestmark = pytest.mark.integration

ANNA = {"email": "Anna@Example.com ", "password": "correct horse battery"}


async def test_first_account_is_admin_and_signs_in(app, db):
    async with client_for(app) as client:
        assert (await client.get("/auth/status")).json() == {
            "setup_required": True,
            "registration_open": True,
            "user": None,
        }
        response = await client.post(
            "/auth/register",
            json={"email": "anna@example.com", "password": "correct horse battery", "display_name": "Anna"},
        )
        assert response.status_code == 201
        assert response.json()["role"] == "admin"
        cookie = response.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie
        assert "secure" not in cookie
        assert (await client.get("/auth/status")).json()["user"]["email"] == "anna@example.com"
        second = await client.post(
            "/auth/register",
            json={"email": "ben@example.com", "password": "correct horse battery"},
            headers={"Origin": ORIGIN},
        )
        assert (second.status_code, second.json()["role"], second.json()["display_name"]) == (
            201,
            "member",
            "ben",
        )
    actions = (await db.scalars(select(AuditLog.action).order_by(AuditLog.created_at))).all()
    assert actions == ["auth.registered", "auth.registered"]


async def test_only_one_of_many_simultaneous_first_accounts_is_admin(app, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "allow_registration", False)

    async def register(number: int) -> int:
        async with client_for(app) as client:
            return (
                await client.post(
                    "/auth/register",
                    json={"email": f"user{number}@example.com", "password": "correct horse battery"},
                )
            ).status_code

    codes = await asyncio.gather(*(register(number) for number in range(6)))
    assert sorted(codes) == [201, 403, 403, 403, 403, 403]
    assert await db.scalar(select(func.count()).where(User.role == "admin")) == 1


async def test_registration_rules(app, anna: Account, monkeypatch):
    async with client_for(app) as client:
        taken = await client.post(
            "/auth/register", json={"email": "ANNA@example.com", "password": "correct horse battery"}
        )
        assert taken.status_code == 409 and "already exists" in taken.json()["detail"]
        for body in (
            {"email": "nope", "password": "correct horse battery"},
            {"email": "x@example.com", "password": "short"},
            {},
        ):
            assert (await client.post("/auth/register", json=body)).status_code == 422
        monkeypatch.setattr(get_settings(), "allow_registration", False)
        assert (
            await client.post(
                "/auth/register", json={"email": "new@example.com", "password": "correct horse battery"}
            )
        ).status_code == 403
        assert (await client.get("/auth/status")).json()["registration_open"] is False


async def test_validation_errors_never_echo_the_password(app, db):
    async with client_for(app) as client:
        response = await client.post("/auth/register", json={"email": "x@example.com", "password": "hunter2"})
        assert response.status_code == 422
        assert "hunter2" not in response.text
        assert response.json()["detail"][0]["loc"] == ["body", "password"]
        broken = await client.post(
            "/auth/login",
            content='{"email": "a", "password": "hunter2',
            headers={"Content-Type": "application/json"},
        )
        assert broken.status_code == 422 and "hunter2" not in broken.text


@pytest.fixture
async def registered(app, db):
    async with client_for(app) as client:
        assert (
            await client.post("/auth/register", json={k: v.strip() for k, v in ANNA.items()})
        ).status_code == 201


async def test_login_logout_and_token(app, db, registered):
    async with client_for(app) as client:
        assert (await client.post("/auth/login", json=ANNA)).json()["email"] == "anna@example.com"
        assert (await client.get("/projects")).status_code == 200
        stolen = client.cookies[SESSION_COOKIE]
        assert (await client.post("/auth/logout", headers={"Origin": ORIGIN})).status_code == 204
        assert SESSION_COOKIE not in client.cookies
        assert (await client.get("/projects")).status_code == 401
        token = (await client.post("/auth/token", json=ANNA)).json()
        assert token["token_type"] == "bearer" and token["expires_in"] == 24 * 3600
    async with client_for(app, stolen) as client:  # signing out ends the token itself
        assert (await client.get("/projects")).status_code == 401
        assert (await client.post("/auth/logout")).status_code == 204
    async with client_for(app, token["access_token"]) as client:
        assert (await client.get("/projects")).status_code == 200
    assert set(await db.scalars(select(AuditLog.action))) == {
        "auth.registered",
        "auth.login",
        "auth.logout",
        "auth.token_created",
    }


async def test_wrong_password_and_unknown_email_look_the_same(app, db, registered):
    async with client_for(app) as client:
        wrong = await client.post("/auth/login", json=ANNA | {"password": "not it at all"})
        unknown = await client.post(
            "/auth/login", json={"email": "nobody@example.com", "password": "not it at all"}
        )
        await db.execute(update(User).values(is_active=False))
        await db.commit()
        disabled = await client.post("/auth/login", json=ANNA)
    assert wrong.status_code == unknown.status_code == disabled.status_code == 401
    assert wrong.json() == unknown.json() == disabled.json()
    failures = (await db.scalars(select(AuditLog).where(AuditLog.action == "auth.login_failed"))).all()
    assert len(failures) == 3 and all("password" not in str(entry.detail) for entry in failures)


async def test_guessing_is_throttled_even_in_parallel(app, db, registered):
    async def guess() -> int:
        async with client_for(app) as client:
            return (await client.post("/auth/login", json=ANNA | {"password": "wrong"})).status_code

    codes = await asyncio.gather(*(guess() for _ in range(ATTEMPTS_PER_ACCOUNT + 5)))
    assert codes.count(401) == ATTEMPTS_PER_ACCOUNT and codes.count(429) == 5
    async with client_for(app) as client:
        blocked = await client.post(
            "/auth/token", json=ANNA
        )  # also with the right password, and on both routes
        assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
        assert "Try again in 15 minutes" in blocked.json()["detail"]
        other = await client.post("/auth/login", json={"email": "ben@example.com", "password": "wrong"})
        assert other.status_code == 401


async def test_success_resets_the_count(app, db, registered, redis):
    async with client_for(app) as client:
        for _ in range(ATTEMPTS_PER_ACCOUNT - 1):
            await client.post("/auth/login", json=ANNA | {"password": "wrong"})
        assert (await client.post("/auth/login", json=ANNA)).status_code == 200
        assert (
            await client.post("/auth/login", json=ANNA | {"password": "wrong"}, headers={"Origin": ORIGIN})
        ).status_code == 401
    keys = [key.decode() for key in await redis.keys("omni:login:*")]
    assert keys and not any("anna" in key for key in keys)
    for key in keys:
        assert await redis.ttl(key) > 0


async def test_sessions_end_when_the_account_changes(app, db, anna: Account):
    await anna.ok("GET", "/projects")
    await db.execute(update(User).where(User.id == anna.user.id).values(token_version=1))
    await db.commit()
    assert "Sign in" in await anna.error("GET", "/projects", 401)


PROTECTED = [
    ("GET", "/sources"),
    ("POST", "/sources/check"),
    ("GET", "/overview"), ("GET", "/projects"), ("POST", "/projects"), ("PATCH", f"/projects/{MISSING}"), ("DELETE", f"/projects/{MISSING}"),
    ("GET", "/schemas"), ("POST", "/schemas"), ("PUT", f"/schemas/{MISSING}"), ("DELETE", f"/schemas/{MISSING}"),
    ("GET", "/credentials"), ("POST", "/credentials"), ("DELETE", f"/credentials/{MISSING}"), ("POST", "/inspect"),
    ("POST", "/jobs"), ("GET", "/jobs"), ("GET", f"/jobs/{MISSING}"), ("DELETE", f"/jobs/{MISSING}"),
    *(("POST", f"/jobs/{MISSING}/{action}") for action in ("pause", "resume", "stop", "rerun")),
    *(("GET", f"/jobs/{MISSING}/{part}") for part in ("bots", "logs", "sites", "pages", "targets", "failures", "profiles", "metrics")),
    ("GET", "/bots"), ("GET", f"/bots/{MISSING}"), ("PATCH", f"/bots/{MISSING}"), ("GET", f"/bots/{MISSING}/metrics"),
    *(("POST", f"/bots/{MISSING}/{action}") for action in ("pause", "resume", "stop")), ("GET", "/bot-types"),
    ("GET", "/records"), ("GET", "/records/facets"), ("GET", f"/records/{MISSING}"), ("DELETE", f"/records/{MISSING}"),
    ("GET", "/export-formats"), ("POST", "/exports"), ("GET", "/exports"), ("GET", f"/exports/{MISSING}/download"), ("DELETE", f"/exports/{MISSING}"),
    ("GET", "/system"), ("POST", "/system/llm-test"), ("GET", "/audit-logs"),
]  # fmt: skip
VALID_BODIES = {
    "PATCH": {"name": "x"},
    "PUT": {"name": "x", "definition": {"fields": [{"name": "title"}]}},
}


async def test_every_route_needs_a_session(app, db):
    """Also proves that the list is complete, so a new route can't be forgotten."""
    known = {
        (method.upper(), path.removeprefix("/api/v1"))
        for path, methods in app.openapi()["paths"].items()
        for method in methods
    }
    public = {
        ("GET", "/auth/status"),
        ("POST", "/auth/register"),
        ("POST", "/auth/login"),
        ("POST", "/auth/token"),
        ("POST", "/auth/logout"),
    }
    import re

    listed = {(method, re.sub(MISSING, "{id}", path)) for method, path in PROTECTED}
    assert listed == {(method, re.sub(r"\{\w+\}", "{id}", path)) for method, path in known - public}
    async with client_for(app) as anonymous, client_for(app, "not-a-token") as forged:
        for method, path in PROTECTED:
            assert (await anonymous.request(method, path)).status_code == 401, (method, path)
            assert (await forged.request(method, path)).status_code == 401, (method, path)


async def test_missing_ids_are_404(anna: Account):
    for method, path in PROTECTED:
        if MISSING in path:
            assert "not found" in await anna.error(method, path, 404, json=VALID_BODIES.get(method)), (
                method,
                path,
            )


async def test_cookie_writes_need_an_allowed_origin(app, anna: Account):
    token = issue_token(anna.user)[0]
    async with client_for(app, cookies={SESSION_COOKIE: token}) as browser:
        assert (await browser.get("/projects", headers={"Origin": "https://evil.example"})).status_code == 200
        for origin in (
            "https://evil.example",
            "null",
            "http://localhost:5173.evil.example",
            "https://test.evil.example",
            None,
        ):
            refused = await browser.post(
                "/projects", json={"name": "Hijacked"}, headers={"Origin": origin} if origin else {}
            )
            assert refused.status_code == 403, origin
            assert "isn't allowed" in refused.json()["detail"]
        # Something in the Authorization header that isn't a bearer token must not switch the check off.
        assert (
            await browser.post("/projects", json={"name": "x"}, headers={"Authorization": "Basic eDp5"})
        ).status_code == 403
        assert (
            await browser.post("/projects", json={"name": "One"}, headers={"Origin": ORIGIN})
        ).status_code == 201
        assert (
            await browser.post("/projects", json={"name": "Two"}, headers={"Origin": "http://test"})
        ).status_code == 201  # same host
        # An invalid bearer token doesn't fall back to the cookie either.
        assert (
            await browser.post("/projects", json={"name": "x"}, headers={"Authorization": "Bearer nope"})
        ).status_code == 401
    async with client_for(app) as client:  # signing someone in to the attacker's account
        assert (
            await client.post("/auth/login", json=ANNA, headers={"Origin": "https://evil.example"})
        ).status_code == 403


async def test_cors(app, db):
    async with client_for(app) as client:
        preflight = {"Access-Control-Request-Method": "POST"}
        allowed = await client.options("/projects", headers=preflight | {"Origin": ORIGIN})
        assert allowed.headers["access-control-allow-origin"] == ORIGIN
        assert allowed.headers["access-control-allow-credentials"] == "true"
        denied = await client.options("/projects", headers=preflight | {"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in denied.headers
