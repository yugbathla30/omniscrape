"""What every response has in common, and serving the dashboard."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_api_support import (
    ORIGIN,
    Account,
    anna_fixture,  # noqa: F401
    app_fixture,  # noqa: F401
    client_for,
)

from omniscrape.api.app import MAX_BODY_BYTES, create_app
from omniscrape.config import get_settings

pytestmark = pytest.mark.integration


async def test_headers(app, db):
    async with client_for(app) as client:
        response = await client.get("/auth/status", headers={"X-Request-ID": "trace-1"})
        assert response.headers["x-request-id"] == "trace-1"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
        assert "strict-transport-security" not in response.headers
        policy = response.headers["content-security-policy"]
        assert (
            "frame-ancestors 'none'" in policy
            and "script-src 'self';" in policy
            and "unsafe-eval" not in policy
        )
        generated = await client.get("/auth/status", headers={"X-Request-ID": "bad\x01id" * 20})
        assert len(generated.headers["x-request-id"]) == 32


async def test_https_settings(db, redis, monkeypatch):
    monkeypatch.setattr(get_settings(), "cookie_secure", True)
    app = create_app()
    async with client_for(app) as client:
        body = {"email": "anna@example.com", "password": "correct horse battery"}
        assert (
            await client.post("/auth/register", json=body, headers={"Origin": "http://test"})
        ).status_code == 403
        response = await client.post("/auth/register", json=body, headers={"Origin": "https://test"})
        assert response.status_code == 201
        assert "secure" in response.headers["set-cookie"].lower()
        assert response.headers["strict-transport-security"]


def test_a_wildcard_origin_is_refused(monkeypatch):
    monkeypatch.setattr(get_settings(), "cors_origins", ["*"])
    with pytest.raises(ValueError, match="exact addresses"):
        create_app()


async def test_body_limit(anna: Account):
    too_big = b'{"name": "' + b"x" * MAX_BODY_BYTES + b'"}'

    async def chunks():
        for start in range(0, len(too_big), 500_000):
            yield too_big[start : start + 500_000]

    json_type = {"Content-Type": "application/json"}
    for content in (too_big, chunks()):
        response = await anna.client.post("/projects", content=content, headers=json_type)
        assert response.status_code == 413 and "limit is 4 MB" in response.json()["detail"]


async def test_unexpected_errors_are_json_and_readable_across_origins(
    app, anna: Account, monkeypatch, capsys
):
    async def broken(*args, **kwargs):
        raise RuntimeError("secret internals")

    monkeypatch.setattr("omniscrape.orchestration.service.queue_length", broken)
    response = await anna.client.get("/overview", headers={"Origin": ORIGIN})
    assert response.status_code == 500
    assert response.headers["x-request-id"] in response.json()["detail"] and "internals" not in response.text
    assert response.headers["access-control-allow-origin"] == ORIGIN


async def test_redis_down_is_a_503(anna: Account, monkeypatch):
    from redis.exceptions import ConnectionError

    async def refuse(*args, **kwargs):
        raise ConnectionError("refused")

    monkeypatch.setattr(
        "omniscrape.api.deps.get_redis", lambda: type("Down", (), {"exists": staticmethod(refuse)})()
    )
    assert "Redis can't be reached" in await anna.error("GET", "/projects", 503)


async def test_docs(app, db):
    async with client_for(app) as client:
        page = await client.get("http://test/api/docs")
        assert page.status_code == 200 and "swagger-ui" in page.text
        policy = page.headers["content-security-policy"]
        script_source = next(part for part in policy.split("; ") if part.startswith("script-src"))
        assert "'sha256-" in script_source and "unsafe" not in script_source
        assert (await client.get("http://test/api/openapi.json")).json()["info"]["title"] == "Omniscrape"


async def test_dashboard(db, redis, tmp_path: Path):
    (tmp_path / "dist" / "assets").mkdir(parents=True)
    (tmp_path / "dist" / "index.html").write_text("<div id=root></div>")
    (tmp_path / "dist" / "assets" / "main-abc123.js").write_text("1")
    (tmp_path / "dist" / "favicon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("secret")
    async with client_for(create_app(tmp_path / "dist")) as client:
        for path in ("/", "/jobs/123/records", "/settings"):
            page = await client.get(f"http://test{path}")
            assert (page.status_code, page.headers["cache-control"]) == (
                200,
                "no-cache",
            ) and "root" in page.text
        script = await client.get("http://test/assets/main-abc123.js")
        assert (
            "immutable" in script.headers["cache-control"] and "javascript" in script.headers["content-type"]
        )
        assert (await client.get("http://test/favicon.svg")).headers["cache-control"] == "no-cache"
        for path in ("/assets/gone.js", "/missing.png", "/api/v1/nothing", "/api"):
            missing = await client.get(f"http://test{path}")
            assert missing.status_code == 404 and missing.json()["detail"], path
        for path in ("/..%2fsecret.txt", "/%2e%2e/secret.txt", "/assets/..%2f..%2fsecret.txt"):
            assert "secret" not in (await client.get(f"http://test{path}")).text
        assert (await client.get("http://test/health")).status_code == 200
        assert (await client.get("/projects")).status_code == 401
