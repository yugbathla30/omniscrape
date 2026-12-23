"""Jobs and bots, on the real orchestration service. The queue is real too; only no worker is listening."""

from __future__ import annotations

import uuid
from datetime import timedelta

import orjson
import pytest
from sqlalchemy import func, select
from test_api_support import (
    MISSING,
    Account,
    add_bot,
    add_job,
    add_page,
    add_records,
    add_target,
    anna_fixture,  # noqa: F401
    app_fixture,  # noqa: F401
    ben_fixture,  # noqa: F401
)

from omniscrape.db.base import utcnow
from omniscrape.db.models import (
    AuditLog,
    BotMetric,
    CrawlTarget,
    ExtractedRecord,
    JobLog,
    ScrapingJob,
    WebsiteProfile,
)
from omniscrape.enums import BotStatus, ErrorClass, JobStatus, TargetStatus
from omniscrape.orchestration.events import channel_for
from omniscrape.orchestration.storage import BlobStore

pytestmark = pytest.mark.integration

NEW = {
    "name": "Openings",
    "instruction": "Get job openings",
    "config": {"start_urls": ["example.com/jobs"], "max_pages": 10},
}


async def actions(db) -> list[str]:
    return list(await db.scalars(select(AuditLog.action).order_by(AuditLog.created_at)))


async def test_create_and_read(db, redis, anna: Account, ben: Account):
    job = await anna.ok("POST", "/jobs", 201, json=NEW)
    assert (job["status"], job["config"]["start_urls"], job["config"]["max_pages"]) == (
        "queued",
        ["https://example.com/jobs"],
        10,
    )
    assert await redis.llen("omni:queue:prepare") == 1
    assert (await anna.ok("GET", f"/jobs/{job['id']}"))["queue"] == {}
    await ben.error("GET", f"/jobs/{job['id']}", 404)
    assert (await ben.ok("GET", "/jobs"))["total"] == 0
    assert await actions(db) == ["job.created"]
    for config in (
        {"start_urls": []},
        {"start_urls": ["ftp://example.com"]},
        NEW["config"] | {"surprise": 1},
        NEW["config"] | {"include_patterns": ["re:("]},
    ):
        await anna.error("POST", "/jobs", 422, json={"config": config})


async def test_limits_and_format_in_the_instruction_count(redis, anna: Account):
    words = "Get job openings. Crawl up to 500 pages, 2 levels deep, and export the results as CSV."
    url = {"start_urls": ["https://example.com"]}

    async def created(**config):
        body = {"instruction": words, "config": url | config}
        found = (await anna.ok("POST", "/jobs", 201, json=body))["config"]
        return tuple(found[key] for key in ("max_pages", "max_depth", "output_format", "export_on_finish"))

    assert await created() == (500, 2, "csv", True)
    assert await created(max_pages=20, export_on_finish=False) == (20, 2, "csv", False)
    assert await created(max_depth=5, output_format="xlsx") == (500, 5, "xlsx", True)


async def test_other_peoples_ids_inside_a_new_job_are_404(anna: Account, ben: Account):
    project = await ben.ok("POST", "/projects", 201, json={"name": "Ben's"})
    schema = await ben.ok(
        "POST", "/schemas", 201, json={"name": "Ben's", "definition": {"fields": [{"name": "title"}]}}
    )
    credential = await ben.ok(
        "POST",
        "/credentials",
        201,
        json={
            "name": "Ben's",
            "domain": "example.com",
            "scheme": "bearer",
            "secret": "x",
            "authorized": True,
        },
    )
    assert (
        await anna.error("POST", "/jobs", 404, json=NEW | {"project_id": project["id"]})
        == "Project not found."
    )
    assert (
        await anna.error("POST", "/jobs", 404, json=NEW | {"schema_id": schema["id"]}) == "Schema not found."
    )
    for id in (credential["id"], "not-an-id"):
        assert (
            await anna.error(
                "POST", "/jobs", 404, json=NEW | {"config": NEW["config"] | {"credential_id": id}}
            )
            == "Credential not found."
        )
    assert (await anna.ok("GET", "/jobs"))["total"] == 0
    mine = await ben.ok(
        "POST",
        "/jobs",
        201,
        json=NEW
        | {
            "project_id": project["id"],
            "schema_id": schema["id"],
            "config": NEW["config"] | {"credential_id": credential["id"]},
        },
    )
    assert mine["config"]["extraction_schema"]["fields"][0]["name"] == "title"


async def test_list_filters(db, anna: Account, ben: Account):
    first = await add_job(db, anna.user, name="Alpha", status=JobStatus.RUNNING)
    await add_job(
        db,
        anna.user,
        name="Beta",
        status=JobStatus.FAILED,
        instruction="Find 100% cotton",
        error_class="dns",
        error="No such host",
    )
    await add_job(db, anna.user, name="Gamma", config={"start_urls": ["https://shop.example/items"]})
    theirs = await add_job(db, ben.user, name="Alpha")

    async def names(**params):
        return sorted(item["name"] for item in (await anna.ok("GET", "/jobs", params=params))["items"])

    assert await names() == ["Alpha", "Beta", "Gamma"]
    assert await names(status=["running", "failed"]) == ["Alpha", "Beta"]
    assert await names(project_id=str(first.project_id)) == ["Alpha"]
    assert await names(search="SHOP.example") == ["Gamma"]
    assert await names(search="100%") == ["Beta"]
    assert await names(limit=1, offset=5) == []
    await anna.error("GET", "/jobs", 404, params={"project_id": str(theirs.project_id)})
    await anna.error("GET", "/jobs", 422, params={"status": "sleeping"})
    [failed] = (await anna.ok("GET", "/jobs", params={"status": "failed"}))["items"]
    assert "did not resolve" in failed["suggestion"]


async def test_pause_resume_stop(db, redis, anna: Account, ben: Account):
    job = await add_job(db, anna.user, status=JobStatus.RUNNING, started_at=utcnow())
    await add_bot(db, job, status=BotStatus.IDLE)
    path = f"/jobs/{job.id}"
    for action in ("pause", "resume", "stop", "rerun"):
        await ben.error("POST", f"{path}/{action}", 404)
    assert "not paused" in await anna.error("POST", f"{path}/resume", 409)
    async with redis.pubsub() as listener:
        await listener.subscribe(channel_for(anna.user.id))
        assert (await listener.get_message(timeout=2))["type"] == "subscribe"
        assert (await anna.ok("POST", f"{path}/pause"))["desired_state"] == "pause"
        events = [orjson.loads(message["data"]) async for message in _drain(listener)]
    assert [event["type"] for event in events] == ["log", "job.updated"] and events[1]["data"][
        "desired_state"
    ] == "pause"
    assert (await anna.ok("GET", f"{path}/bots"))[0]["status"] == "paused"
    assert "already paused" in await anna.error("POST", f"{path}/pause", 409)
    assert (await anna.ok("POST", f"{path}/resume"))["desired_state"] == "run"
    assert (await anna.ok("POST", f"{path}/stop"))["status"] == "stopping"
    assert "already stopping" in await anna.error("POST", f"{path}/stop", 409)
    assert await actions(db) == ["job.paused", "job.resumed", "job.stopped"]
    assert [line["message"] for line in await anna.ok("GET", f"{path}/logs")] == [
        "You asked to pause this job",
        "You asked to resume this job",
        "You asked to stop this job",
    ]


async def _drain(listener):
    while message := await listener.get_message(ignore_subscribe_messages=True, timeout=0.5):
        yield message


async def test_delete(db, anna: Account, ben: Account):
    job = await add_job(db, anna.user, status=JobStatus.PAUSED)
    assert "Stop it first" in await anna.error("DELETE", f"/jobs/{job.id}", 409)
    done = await add_job(db, anna.user)
    key = await BlobStore().put(b"page of a deleted job", ".html")
    page = await add_page(db, done, blob_key=key)
    await add_target(db, done, page_id=page.id)
    [first] = await add_records(db, done, {"title": "A"}, page_id=page.id)
    await add_records(db, done, {"title": "A"}, status="duplicate", duplicate_of=first.id)
    await ben.error("DELETE", f"/jobs/{done.id}", 404)
    await anna.ok("DELETE", f"/jobs/{done.id}", 204)
    await anna.error("GET", f"/jobs/{done.id}", 404)
    assert await db.scalar(select(func.count()).select_from(ExtractedRecord)) == 0
    assert not BlobStore().path_for(key).exists()


async def test_rerun_keeps_the_settings(db, redis, anna: Account):
    schema = await anna.ok(
        "POST", "/schemas", 201, json={"name": "S", "definition": {"fields": [{"name": "title"}]}}
    )
    original = await anna.ok("POST", "/jobs", 201, json=NEW | {"schema_id": schema["id"], "priority": 2})
    again = await anna.ok("POST", f"/jobs/{original['id']}/rerun", 201)
    assert again["id"] != original["id"] and again["status"] == "queued"
    same = ("name", "instruction", "project_id", "schema_id", "priority", "config")
    assert {key: again[key] for key in same} == {key: original[key] for key in same}
    assert await redis.llen("omni:queue:prepare") == 2
    entry = await db.scalar(select(AuditLog).where(AuditLog.action == "job.rerun"))
    assert entry.entity_id == again["id"] and entry.detail["rerun_of"] == original["id"]


async def test_logs(db, anna: Account):
    job = await add_job(db, anna.user)
    bot = await add_bot(db, job)
    db.add_all(
        [
            JobLog(
                job_id=job.id,
                bot_id=bot.id if n % 2 else None,
                level="error" if n == 7 else "info",
                event="page.fetched",
                message=f"Line {n}",
                context={"url": f"https://example.com/{n}"},
            )
            for n in range(10)
        ]
    )
    await db.commit()
    path = f"/jobs/{job.id}/logs"

    async def lines(**params):
        found = await anna.ok("GET", path, params=params)
        assert [line["seq"] for line in found] == sorted(line["seq"] for line in found)
        return [int(line["message"].split()[1]) for line in found]

    everything = await anna.ok("GET", path)
    seq = [line["seq"] for line in everything]
    assert len(seq) == 10
    assert await lines(limit=3) == [7, 8, 9]
    assert await lines(limit=3, before_seq=seq[7]) == [4, 5, 6]
    assert await lines(limit=3, after_seq=seq[1]) == [2, 3, 4]
    assert await lines(after_seq=seq[9]) == []
    assert await lines(level=["error", "warning"]) == [7]
    assert await lines(bot_id=str(bot.id)) == [1, 3, 5, 7, 9]
    assert await lines(search="line 4") == [4] == await lines(search="example.com/4")
    await anna.error("GET", path, 422, params={"level": "loud"})


async def test_pages_and_targets(db, anna: Account):
    job = await add_job(db, anna.user)
    await add_page(db, job, "https://example.com/a", title="Alpha")
    await add_page(
        db,
        job,
        "https://example.com/b",
        title="Beta",
        change_status="changed",
        page_metadata={"og:type": "website"},
    )
    await add_target(
        db, job, status=TargetStatus.BLOCKED, error_class=ErrorClass.CAPTCHA, error="CAPTCHA shown"
    )
    await add_target(db, job, kind="document", status=TargetStatus.DONE)
    pages = await anna.ok("GET", f"/jobs/{job.id}/pages")
    assert pages["total"] == 2
    [beta] = (await anna.ok("GET", f"/jobs/{job.id}/pages", params={"change_status": "changed"}))["items"]
    assert beta["page_metadata"] == {"og:type": "website"}
    assert (await anna.ok("GET", f"/jobs/{job.id}/pages", params={"search": "ALPHA"}))["total"] == 1
    [blocked] = (await anna.ok("GET", f"/jobs/{job.id}/targets", params={"status": "blocked"}))["items"]
    assert "never bypassed" in blocked["suggestion"]
    assert (await anna.ok("GET", f"/jobs/{job.id}/targets", params={"kind": "document"}))["items"][0][
        "suggestion"
    ] is None
    assert (await anna.ok("GET", f"/jobs/{job.id}"))["queue"] == {"blocked": 1, "done": 1}


async def test_sites_say_what_became_of_each(db, anna: Account, ben: Account):
    urls = ["https://good.test/a", "https://shut.test/", "https://later.test/", "https://good.test/b"]
    job = await add_job(db, anna.user, config={"start_urls": urls})

    async def target(domain: str, status: str, **values):
        await add_target(
            db, job, url=f"https://{domain}/", domain=domain, status=status, **({"metered": True} | values)
        )

    await target("good.test", "done")
    robots = {"error": "robots.txt disallows this address", "error_class": "robots_disallowed"}
    await target("good.test", "skipped", **robots)
    await target("shut.test", "blocked", error="The server answered 403 Forbidden", error_class="refused")
    for _ in range(3):
        await target("shut.test", "skipped", **robots)
    good, shut, later = await anna.ok("GET", f"/jobs/{job.id}/sites")
    assert (good["domain"], good["url"], good["read"], good["skipped"]) == ("good.test", urls[0], 1, 1)
    assert (shut["closed"], shut["skipped"], shut["error"]) == (1, 3, "The server answered 403 Forbidden")
    assert (later["domain"], later["read"], later["error"]) == ("later.test", 0, None)
    await ben.error("GET", f"/jobs/{job.id}/sites", 404)


async def test_records_are_counted_for_their_site(db, anna: Account):
    job = await add_job(db, anna.user, config={"start_urls": ["https://good.test/", "https://dull.test/"]})
    page = await add_page(db, job, "https://good.test/")
    for kind in ("page", "structured"):  # two kinds of work on one address must not count its records twice
        db.add(
            CrawlTarget(
                job_id=job.id,
                url=page.url,
                url_hash=page.url_hash,
                domain="good.test",
                kind=kind,
                status="done",
            )
        )
    await db.commit()
    await add_records(db, job, {"a": 1}, {"a": 2}, page_id=page.id)
    await add_records(db, job, {"a": 1}, page_id=page.id, status="duplicate")
    good, dull = await anna.ok("GET", f"/jobs/{job.id}/sites")
    assert (good["records"], dull["records"]) == (2, 0)


async def test_failures_are_grouped_with_advice(db, anna: Account):
    job = await add_job(db, anna.user)
    for n in range(7):
        await add_target(
            db,
            job,
            url=f"https://example.com/{n}",
            status=TargetStatus.FAILED,
            error_class=ErrorClass.TIMEOUT,
            error=f"No answer after {n} s",
            updated_at=utcnow() + timedelta(seconds=n),
        )
    await add_target(
        db, job, status=TargetStatus.SKIPPED, error_class=ErrorClass.ROBOTS_DISALLOWED, error="Disallowed"
    )
    await add_target(db, job, status=TargetStatus.SKIPPED, error_class=ErrorClass.OUT_OF_SCOPE)
    await add_target(db, job, status=TargetStatus.PENDING, error_class=ErrorClass.TIMEOUT, error="Will retry")
    timeout, robots = await anna.ok("GET", f"/jobs/{job.id}/failures")
    assert (timeout["error_class"], timeout["count"], timeout["reason"]) == (
        "timeout",
        7,
        "No answer after 6 s",
    )
    assert timeout["sample_urls"] == [f"https://example.com/{n}" for n in (6, 5, 4, 3, 2)]
    assert robots["error_class"] == "robots_disallowed" and "robots.txt" in robots["suggestion"]
    assert await anna.ok("GET", f"/jobs/{(await add_job(db, anna.user)).id}/failures") == []


async def test_profiles_keep_the_order_of_the_request(db, anna: Account):
    urls = ["https://second.test/", "https://first.test/a", "https://unseen.test/", "https://first.test/b"]
    job = await add_job(db, anna.user, config={"start_urls": urls})
    assert await anna.ok("GET", f"/jobs/{job.id}/profiles") == []
    for domain, paged in (("first.test", False), ("second.test", False), ("first.test", True)):
        url = f"https://{domain}/"
        traits = {"paginated": {"detected": paged, "confidence": 0.9}}
        profile = {"url": url, "final_url": url, "domain": domain, "traits": traits}
        db.add(
            WebsiteProfile(
                owner_id=anna.user.id, job_id=job.id, domain=domain, start_url=url, profile=profile
            )
        )
        await db.commit()
    second, first = await anna.ok("GET", f"/jobs/{job.id}/profiles")
    assert (second["domain"], first["domain"]) == ("second.test", "first.test")
    assert first["traits"]["paginated"]["detected"] is True  # the later look at the same site counts


async def test_metrics_add_up_over_bots(db, anna: Account, ben: Account):
    job = await add_job(db, anna.user)
    first, second = await add_bot(db, job), await add_bot(db, job)
    start = utcnow()

    def sample(bot, seconds, pages, memory):
        return BotMetric(
            bot_id=bot.id,
            job_id=job.id,
            pages=pages,
            memory_mb=memory,
            cpu_percent=10,
            sampled_at=start + timedelta(seconds=seconds),
        )

    db.add_all(
        [
            sample(first, 0, 1, 100),
            sample(first, 5, 4, 100),
            sample(second, 1, 2, 50),
            sample(second, 12, 9, 70),
        ]
    )
    await db.commit()
    points = await anna.ok("GET", f"/jobs/{job.id}/metrics")
    # The first bot has ended by the second slot: its pages still count, its memory doesn't.
    assert [(point["pages"], point["memory_mb"]) for point in points] == [(6, 150.0), (13, 70.0)]
    assert points[0]["sampled_at"] < points[1]["sampled_at"]
    db.add_all([sample(first, n * 5, n, 100) for n in range(3, 1500)])
    await db.commit()
    points = await anna.ok("GET", f"/jobs/{job.id}/metrics")
    assert 150 < len(points) <= 200 and points[-1]["pages"] == 1499 + 9
    assert await anna.ok("GET", f"/jobs/{(await add_job(db, anna.user)).id}/metrics") == []
    metrics = await anna.ok("GET", f"/bots/{second.id}/metrics")
    assert [metric["pages"] for metric in metrics] == [2, 9]
    assert len(await anna.ok("GET", f"/bots/{first.id}/metrics")) == 200
    await ben.error("GET", f"/bots/{second.id}/metrics", 404)


# ---------------------------------------------------------------- bots


async def test_bot_list(db, anna: Account, ben: Account):
    job = await add_job(db, anna.user, name="Running", status=JobStatus.RUNNING)
    await add_bot(db, job, name="Finder", status=BotStatus.RUNNING)
    await add_bot(db, job, name="Checker", bot_type="validation", status=BotStatus.IDLE)
    await add_bot(db, job, name="Done", status=BotStatus.COMPLETED)
    await add_target(db, job, status=TargetStatus.DONE)
    await add_target(db, job)
    theirs = await add_job(db, ben.user)
    await add_bot(db, theirs)

    async def names(**params):
        return [item["name"] for item in (await anna.ok("GET", "/bots", params=params))["items"]]

    assert await names() == ["Finder", "Checker", "Done"]
    assert await names(active=True) == ["Finder", "Checker"]
    assert await names(active=False) == ["Done"]
    assert await names(status=["running", "completed"]) == ["Finder", "Done"]
    assert await names(bot_type="validation") == ["Checker"]
    assert len(await names(job_id=str(job.id))) == 3
    await anna.error("GET", "/bots", 404, params={"job_id": str(theirs.id)})
    [finder] = (await anna.ok("GET", "/bots", params={"status": "running"}))["items"]
    assert (finder["job_name"], finder["progress"]) == ("Running", 0.5)


async def test_bot_controls(db, anna: Account, ben: Account):
    job = await add_job(db, anna.user, status=JobStatus.RUNNING)
    bot = await add_bot(db, job, status=BotStatus.IDLE)
    path = f"/bots/{bot.id}"
    for method, route in (
        ("GET", path),
        ("PATCH", path),
        ("POST", f"{path}/pause"),
        ("POST", f"{path}/resume"),
        ("POST", f"{path}/stop"),
    ):
        await ben.error(method, route, 404, json={"name": "Mine"} if method == "PATCH" else None)
    assert (await anna.ok("PATCH", path, json={"name": " Scout "}))["name"] == "Scout"
    await anna.error("PATCH", path, 422, json={"name": " "})
    assert (await anna.ok("POST", f"{path}/pause"))["status"] == "paused"
    assert "already paused" in await anna.error("POST", f"{path}/pause", 409)
    assert (await anna.ok("POST", f"{path}/resume"))["desired_state"] == "run"
    assert (await anna.ok("POST", f"{path}/stop"))["status"] == "stopped"
    assert "already finished" in await anna.error("POST", f"{path}/stop", 409)
    assert await actions(db) == ["bot.renamed", "bot.paused", "bot.resumed", "bot.stopped"]
    assert (await db.scalars(select(JobLog.bot_id))).all() == [bot.id] * 3


async def test_bot_types(anna: Account):
    types = {item["type"]: item for item in await anna.ok("GET", "/bot-types")}
    assert set(types) == {"discovery", "browser", "api", "document", "structured_data", "media", "validation"}
    assert types["discovery"]["consumes"] == ["page"] and types["discovery"]["uses_network"] is True


async def test_a_job_deleted_in_the_meantime(db, anna: Account):
    job = await add_job(db, anna.user)
    await db.execute(ScrapingJob.__table__.delete().where(ScrapingJob.id == job.id))
    await db.commit()
    await anna.error("GET", f"/jobs/{job.id}/logs", 404)
    await anna.error("GET", f"/jobs/{uuid.uuid4()}", 404)
    await anna.error("GET", f"/jobs/{MISSING}x", 422)
