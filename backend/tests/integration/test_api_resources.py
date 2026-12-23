"""Projects, schemas, credentials, inspect, system, audit log and overview."""

from __future__ import annotations

import sys
import types
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from test_api_support import (
    MISSING,
    Account,
    add_bot,
    add_job,
    add_page,
    add_records,
    add_target,
    admin_fixture,  # noqa: F401
    anna_fixture,  # noqa: F401
    app_fixture,  # noqa: F401
    ben_fixture,  # noqa: F401
)

from omniscrape.config import get_settings
from omniscrape.contracts import ExtractionPlan, SiteProfile
from omniscrape.db.base import utcnow
from omniscrape.db.models import AuditLog, Credential, ExportJob, ExtractedRecord, ScrapingJob, WorkerNode
from omniscrape.enums import ErrorClass, JobStatus, RecordStatus, TargetStatus
from omniscrape.errors import LLMError, SsrfError
from omniscrape.orchestration.storage import BlobStore
from omniscrape.security.crypto import decrypt

pytestmark = pytest.mark.integration

SCHEMA = {
    "entity": "job_opening",
    "fields": [{"name": "title", "required": True}, {"name": "salary", "type": "number"}],
}


# ---------------------------------------------------------------- projects


async def test_projects(db, anna: Account, ben: Account):
    project = await anna.ok(
        "POST", "/projects", 201, json={"name": "  Job   boards ", "description": "Openings"}
    )
    assert (project["name"], project["job_count"], project["record_count"]) == ("Job boards", 0, 0)
    assert "already have" in await anna.error("POST", "/projects", 409, json={"name": "Job boards"})
    await ben.ok("POST", "/projects", 201, json={"name": "Job boards"})  # names are per person
    assert await anna.error("POST", "/projects", 422, json={"name": "   "}) == "Enter a name."

    renamed = await anna.ok("PATCH", f"/projects/{project['id']}", json={"name": "Boards"})
    assert (renamed["name"], renamed["description"]) == ("Boards", "Openings")
    await anna.ok("POST", "/projects", 201, json={"name": "Other"})
    await anna.error("PATCH", f"/projects/{project['id']}", 409, json={"name": "Other"})
    await ben.error("PATCH", f"/projects/{project['id']}", 404, json={"name": "Mine now"})
    await ben.error("DELETE", f"/projects/{project['id']}", 404)

    page = await anna.ok("GET", "/projects", params={"limit": 1})
    assert (page["total"], len(page["items"])) == (2, 1)
    await anna.error("GET", "/projects", 422, params={"limit": 501})
    assert (await ben.ok("GET", "/projects"))["total"] == 1


async def test_deleting_a_project_takes_its_jobs_and_files(db, anna: Account):
    job = await add_job(db, anna.user, records_extracted=5, status=JobStatus.RUNNING)
    other = await add_job(db, anna.user)
    project = (await anna.ok("GET", "/projects"))["items"]
    assert {item["record_count"] for item in project} == {0, 5}
    assert "Stop it first" in await anna.error("DELETE", f"/projects/{job.project_id}", 409)

    store = BlobStore()
    only_here, shared = await store.put(b"only here", ".html"), await store.put(b"shared", ".html")
    await add_page(db, job, blob_key=only_here)
    await add_page(db, job, blob_key=shared)
    await add_page(db, other, blob_key=shared)
    export_file = store.path_for("exports/abc.csv")
    export_file.parent.mkdir(parents=True, exist_ok=True)
    export_file.write_text("x")
    db.add(
        ExportJob(
            owner_id=anna.user.id, job_id=job.id, format="csv", file_key="exports/abc.csv", status="completed"
        )
    )
    await db.execute(update(ScrapingJob).where(ScrapingJob.id == job.id).values(status=JobStatus.STOPPED))
    await db.commit()
    await anna.ok("DELETE", f"/projects/{job.project_id}", 204)
    assert (await anna.ok("GET", "/jobs"))["total"] == 1
    assert not store.path_for(only_here).exists() and not export_file.exists()
    assert store.path_for(shared).exists()


# ---------------------------------------------------------------- schemas


async def test_schemas(anna: Account, ben: Account):
    schema = await anna.ok("POST", "/schemas", 201, json={"name": "Openings", "definition": SCHEMA})
    assert schema["definition"]["fields"][1]["type"] == "number"
    await anna.error("POST", "/schemas", 409, json={"name": "Openings", "definition": SCHEMA})
    changed = await anna.ok(
        "PUT",
        f"/schemas/{schema['id']}",
        json={"name": "Jobs", "definition": SCHEMA | {"entity": "Job Post"}},
    )
    assert (changed["name"], changed["definition"]["entity"]) == ("Jobs", "job_post")
    await ben.error("PUT", f"/schemas/{schema['id']}", 404, json={"name": "Jobs", "definition": SCHEMA})
    await ben.error("DELETE", f"/schemas/{schema['id']}", 404)
    assert (await ben.ok("GET", "/schemas"))["total"] == 0
    for definition in (
        {"fields": []},
        {"fields": [{"name": "a"}, {"name": "A"}]},
        {"fields": [{"name": "9"}]},
    ):
        await anna.error("POST", "/schemas", 422, json={"name": "Bad", "definition": definition})
    await anna.ok("DELETE", f"/schemas/{schema['id']}", 204)
    assert await anna.ok("GET", "/schemas") == {"items": [], "total": 0}


# ---------------------------------------------------------------- credentials


CREDENTIAL = {
    "name": "Partner API",
    "domain": "https://API.Example.com/v1",
    "scheme": "bearer",
    "secret": "s3cret-token",
    "authorized": True,
}


async def test_credentials_are_encrypted_and_never_returned(db, anna: Account, ben: Account):
    response = await anna.client.post("/credentials", json=CREDENTIAL)
    assert response.status_code == 201 and "s3cret" not in response.text
    created = response.json()
    assert (created["domain"], created["header_name"], created["last_used_at"]) == (
        "api.example.com",
        "Authorization",
        None,
    )
    stored = await db.scalar(select(Credential))
    assert b"s3cret" not in stored.secret_encrypted and decrypt(stored.secret_encrypted) == "s3cret-token"
    assert "s3cret" not in (await anna.client.get("/credentials")).text
    assert "s3cret" not in str((await db.scalars(select(AuditLog.detail))).all())
    await anna.error("POST", "/credentials", 409, json=CREDENTIAL)
    await ben.error("DELETE", f"/credentials/{created['id']}", 404)
    assert (await ben.ok("GET", "/credentials"))["total"] == 0
    await anna.ok("DELETE", f"/credentials/{created['id']}", 204)
    assert sorted(await db.scalars(select(AuditLog.action))) == ["credential.created", "credential.deleted"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"authorized": False}, "True"),
        ({"domain": "com"}, "unrelated sites"),
        ({"domain": "co.uk"}, "unrelated sites"),
        ({"domain": "github.io"}, "unrelated sites"),
        ({"domain": "exa mple.com"}, "Enter a domain"),
        ({"domain": "*.example.com"}, "Enter a domain"),
        ({"domain": "http://[bad"}, "Enter a domain"),
        ({"secret": "abc\r\nX-Admin: 1"}, "line break"),
        ({"scheme": "basic", "secret": "no-colon"}, "username:password"),
        ({"scheme": "header", "header_name": "Host"}, "can't be used"),
        ({"scheme": "header", "header_name": "X: y"}, "pattern"),
    ],
)  # fmt: skip
async def test_credential_rules(anna: Account, change, expected):
    response = await anna.client.post("/credentials", json=CREDENTIAL | change)
    assert response.status_code == 422 and expected in response.text
    assert "s3cret" not in response.text


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("127.0.0.1:9000", "127.0.0.1"),
        ("localhost", "localhost"),
        ("[::1]", "::1"),
        ("bücher.example", "xn--bcher-kva.example"),
    ],
)
async def test_credential_domains(anna: Account, given, stored):
    assert (await anna.ok("POST", "/credentials", 201, json=CREDENTIAL | {"domain": given}))[
        "domain"
    ] == stored


# ---------------------------------------------------------------- inspect. The site reader and planner have tests of their own


@pytest.fixture
def reader(monkeypatch):
    """Replace the modules that /inspect loads on demand. `reader.outcome` is a profile to return or an error to raise."""
    state = types.SimpleNamespace(
        outcome=SiteProfile(
            url="https://example.com", final_url="https://example.com/", domain="example.com"
        ),
        planned=[],
        llm_error=None,
        provider=None,
    )

    class Fetcher:
        def __init__(self, settings, *, redis=None): ...
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args): ...

    async def inspect_site(url, fetcher):
        if isinstance(state.outcome, Exception):
            raise state.outcome
        return state.outcome, None

    async def make_plan(instruction, config, profile, sample, llm):
        state.planned.append((instruction, config.start_urls, config.render, profile.failure))
        return ExtractionPlan(summary=f"Plan for {profile.domain}")

    class Provider:
        async def complete_json(self, *, system, prompt, schema):
            if state.llm_error:
                raise state.llm_error
            return {"answer": "ready"}

        async def aclose(self): ...

    modules = {
        "omniscrape.net.fetcher": {"SafeFetcher": Fetcher},
        "omniscrape.net.urls": {"host_of": lambda url: url.split("/")[2], "NATIVE": True},
        "omniscrape.detection.engine": {"inspect_site": inspect_site},
        "omniscrape.planner.planner": {"make_plan": make_plan},
        "omniscrape.llm.base": {"get_provider": lambda settings: Provider() if state.provider else None},
    }
    for name, content in modules.items():
        module = types.ModuleType(name)
        module.__dict__.update(content)
        monkeypatch.setitem(sys.modules, name, module)
        parent, _, child = name.rpartition(".")
        __import__(parent)
        monkeypatch.setattr(sys.modules[parent], child, module, raising=False)
    return state


async def test_inspect(anna: Account, reader):
    found = await anna.ok(
        "POST", "/inspect", json={"url": "example.com/jobs", "instruction": "Get openings", "render": "never"}
    )
    assert found["profile"]["domain"] == "example.com" and found["plan"]["summary"] == "Plan for example.com"
    assert reader.planned == [("Get openings", ["https://example.com/jobs"], "never", None)]
    assert "Not a web address" in await anna.error("POST", "/inspect", 422, json={"url": "ftp://example.com"})


async def test_inspect_explains_a_site_it_cannot_read(anna: Account, reader):
    reader.outcome = SsrfError("10.0.0.1 is a private address")
    failure = (await anna.ok("POST", "/inspect", json={"url": "http://10.0.0.1"}))["profile"]["failure"]
    assert (
        failure["error_class"] == "ssrf_blocked"
        and "private" in failure["reason"]
        and "public address" in failure["suggestion"]
    )
    reader.outcome = TimeoutError()
    failure = (await anna.ok("POST", "/inspect", json={"url": "https://slow.example"}))["profile"]["failure"]
    assert failure["error_class"] == "timeout"


# ---------------------------------------------------------------- system


async def test_system(db, anna: Account, reader, redis):
    now = utcnow()
    db.add_all(
        [
            WorkerNode(id="w1", hostname="box", pid=1, slots=8, heartbeat_at=now, started_at=now),
            WorkerNode(
                id="w2",
                hostname="box",
                pid=2,
                slots=8,
                heartbeat_at=now - timedelta(minutes=5),
                started_at=now,
            ),
            WorkerNode(
                id="w3", hostname="box", pid=3, slots=8, heartbeat_at=now - timedelta(days=5), started_at=now
            ),
        ]
    )
    await db.commit()
    job = await anna.ok("POST", "/jobs", 201, json={"config": {"start_urls": ["https://example.com"]}})
    system = await anna.ok("GET", "/system")
    assert {worker["id"]: worker["healthy"] for worker in system["workers"]} == {"w1": True, "w2": False}
    assert system["queues"] == {
        "bots_high": 0,
        "bots_normal": 0,
        "bots_low": 0,
        "prepare": 1,
        "exports": 0,
    }, job
    assert system["llm"] == {"enabled": False, "provider": None, "model": None, "base_url_host": None}
    assert system["limits"]["max_pages_per_job"] == get_settings().max_pages_per_job
    assert system["native_core"] is True and system["version"] and system["user_agent"]
    assert get_settings().secret_key.get_secret_value() not in str(system)


async def test_llm_test_is_for_admins(admin: Account, anna: Account, reader):
    assert "administrator" in await anna.error("POST", "/system/llm-test", 403)
    result = await admin.ok("POST", "/system/llm-test")
    assert result["ok"] is False and "OMNI_LLM_PROVIDER" in result["error"]
    reader.provider = True
    result = await admin.ok("POST", "/system/llm-test")
    assert result["ok"] is True and result["error"] is None and result["latency_ms"] >= 0
    reader.llm_error = LLMError("Model not found")
    assert (await admin.ok("POST", "/system/llm-test"))["error"] == "Model not found"


async def test_audit_log(db, admin: Account, anna: Account):
    await anna.ok("POST", "/credentials", 201, json=CREDENTIAL)
    await admin.ok("POST", "/credentials", 201, json=CREDENTIAL)
    await admin.ok("POST", "/jobs", 201, json={"config": {"start_urls": ["https://example.com"]}})
    mine = await anna.ok("GET", "/audit-logs")
    assert [(entry["action"], entry["user_id"]) for entry in mine["items"]] == [
        ("credential.created", str(anna.user.id))
    ]
    assert mine["items"][0]["ip_address"] == "127.0.0.1"
    assert (await admin.ok("GET", "/audit-logs"))["total"] == 3
    assert (await admin.ok("GET", "/audit-logs", params={"action": "credential"}))["total"] == 2
    assert (await admin.ok("GET", "/audit-logs", params={"action": "job.created"}))["total"] == 1
    assert (await admin.ok("GET", "/audit-logs", params={"action": "%"}))["total"] == 0


# ---------------------------------------------------------------- overview


@pytest.mark.parametrize(("period", "slots"), [("24h", 24), ("7d", 28), ("30d", 30)])
async def test_empty_overview_has_every_bucket(anna: Account, period, slots):
    overview = await anna.ok("GET", "/overview", params={"range": period})
    assert len(overview["activity"]) == slots
    assert all(point["pages"] == point["records"] == point["failures"] == 0 for point in overview["activity"])
    assert overview["totals"]["jobs"] == 0 and overview["totals"]["success_rate"] is None


async def test_overview_counts_only_my_recent_work(db, anna: Account, ben: Account):
    await anna.error("GET", "/overview", 422, params={"range": "1y"})
    job = await add_job(db, anna.user, status=JobStatus.RUNNING)
    old = await add_job(
        db,
        anna.user,
        name="Old",
        created_at=utcnow() - timedelta(days=3),
        finished_at=utcnow() - timedelta(days=3),
    )
    theirs = await add_job(db, ben.user, status=JobStatus.RUNNING)
    await add_bot(db, job, status="running", pages_processed=30, active_seconds=60.0)
    await add_bot(db, job, status="completed", pages_processed=10, active_seconds=20.0)
    await add_bot(db, theirs, status="running")
    for owner_job in (job, theirs):
        for _ in range(3):
            await add_page(db, owner_job)
        await add_records(db, owner_job, {"title": "a"}, {"title": "b"})
        await add_target(db, owner_job)
        await add_target(db, owner_job, status=TargetStatus.FAILED, error_class=ErrorClass.TIMEOUT)
    await add_page(db, old, fetched_at=utcnow() - timedelta(days=3))
    await add_records(db, job, {"title": "c"}, record_type="article")

    day = await anna.ok("GET", "/overview")
    assert day["totals"] == {
        "jobs": 1, "active_jobs": 1, "active_bots": 1, "pages_crawled": 3, "records_extracted": 3, "failed_requests": 1,
        "queue_length": 1, "pages_per_minute": 30.0, "success_rate": 0.75,
    }  # fmt: skip
    assert day["records_by_type"] == [
        {"record_type": "job_opening", "count": 2},
        {"record_type": "article", "count": 1},
    ]
    assert (
        day["failures_by_class"][0]["error_class"] == "timeout"
        and "page timeout" in day["failures_by_class"][0]["suggestion"]
    )
    assert [item["name"] for item in day["recent_jobs"]] == ["Openings", "Old"]
    assert sum(point["pages"] for point in day["activity"]) == 3
    week = await anna.ok("GET", "/overview", params={"range": "7d"})
    assert (week["totals"]["jobs"], week["totals"]["pages_crawled"]) == (2, 4)


# ---------------------------------------------------------------- the application itself


async def test_health(app, db, monkeypatch):
    from test_api_support import client_for

    async with client_for(app) as client:
        assert (await client.get("http://test/health")).json() == {
            "status": "ok",
            "database": "ok",
            "redis": "ok",
        }

        async def down():
            raise ConnectionError("refused")

        monkeypatch.setattr("omniscrape.api.app._ping_database", down)
        response = await client.get("http://test/health")
        assert (response.status_code, response.json()["database"], response.json()["redis"]) == (
            503,
            "unavailable",
            "ok",
        )


async def test_text_the_database_cannot_store_is_a_422(db, anna: Account):
    assert "can't be stored" in await anna.error("POST", "/projects", 422, json={"name": "a\u0000b"})
    job = await add_job(db, anna.user)
    await anna.error("GET", "/records", 422, params={"job_id": str(job.id), "search": "\x00"})
    assert (
        await db.scalar(
            select(func.count())
            .select_from(ExtractedRecord)
            .where(ExtractedRecord.status == RecordStatus.VALID)
        )
        == 0
    )
    await anna.error("GET", f"/jobs/{MISSING}", 404)
