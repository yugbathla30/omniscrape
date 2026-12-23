"""Scheduler and service decisions, one tick at a time, without any worker."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from omniscrape.contracts import FieldSpec, JobConfig, SchemaSpec
from omniscrape.db.base import utcnow
from omniscrape.db.models import (
    Bot,
    CrawledPage,
    CrawlTarget,
    Credential,
    ExtractedRecord,
    ExtractionSchema,
    JobLog,
    ScrapingJob,
    User,
)
from omniscrape.db.session import session_scope
from omniscrape.enums import BotStatus, JobStatus
from omniscrape.orchestration import scheduler as scheduler_module
from omniscrape.orchestration import service
from omniscrape.orchestration.prepare import crew
from omniscrape.orchestration.scheduler import Scheduler
from omniscrape.orchestration.storage import BlobStore
from omniscrape.schemas import JobCreate

pytestmark = pytest.mark.integration


@pytest.fixture
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(
        scheduler_module, "enqueue_bot", lambda bot_id, priority: messages.append(("bot", bot_id))
    )
    monkeypatch.setattr(
        scheduler_module, "enqueue_prepare", lambda job_id: messages.append(("prepare", job_id))
    )
    monkeypatch.setattr(
        scheduler_module, "enqueue_export", lambda export_id: messages.append(("export", export_id))
    )
    return messages


@pytest.fixture
async def user(db):
    user = User(email="a@example.com", password_hash="x")
    db.add(user)
    await db.commit()
    return user


async def make_job(user, bots, **values):
    async with session_scope() as session:
        job = await service.create_job(
            session, user, JobCreate(config=JobConfig(start_urls=["https://example.com"]))
        )
        for key, value in ({"status": JobStatus.RUNNING, "started_at": utcnow()} | values).items():
            setattr(job, key, value)
        rows = [Bot(job_id=job.id, bot_type=kind, name=kind, status=status) for kind, status in bots]
        session.add_all(rows)
        await session.flush()
        return job.id, [b.id for b in rows]


async def add(*rows):
    async with session_scope() as session:
        session.add_all(rows)


def target(job_id, kind="page", status="pending", **values):
    return CrawlTarget(
        job_id=job_id,
        kind=kind,
        url=f"https://example.com/{uuid.uuid4()}",
        url_hash=uuid.uuid4().hex,
        domain="example.com",
        status=status,
        **values,
    )


async def state(job_id):
    async with session_scope() as session:
        job = await session.get_one(ScrapingJob, job_id)
        bots = {b.bot_type: b.status for b in await session.scalars(select(Bot).where(Bot.job_id == job_id))}
    return job, bots


async def test_idle_bot_is_woken_only_when_it_has_work(user, redis, sent):
    job_id, [discovery, document] = await make_job(user, [("discovery", "idle"), ("document", "idle")])
    await add(target(job_id, "document"))
    await Scheduler(redis).tick()
    assert sent == [("bot", document)]
    assert (await state(job_id))[1] == {"discovery": "idle", "document": "queued"}


async def test_raw_records_wake_the_validation_bot(user, redis, sent):
    job_id, [_, validation] = await make_job(user, [("discovery", "idle"), ("validation", "idle")])
    await add(
        ExtractedRecord(
            job_id=job_id,
            record_type="x",
            source_url="u",
            data={"a": 1},
            method="m",
            fingerprint="f",
            status="raw",
        )
    )
    await Scheduler(redis).tick()
    assert sent == [("bot", validation)]


async def test_job_finishes_when_nothing_is_left(user, redis, sent):
    job_id, _ = await make_job(user, [("discovery", "idle"), ("validation", "idle")])
    await add(
        target(job_id, status="done", attempts=1),
        CrawledPage(job_id=job_id, url="u", final_url="u", url_hash="h"),
        ExtractedRecord(
            job_id=job_id,
            record_type="x",
            source_url="u",
            data={},
            method="m",
            fingerprint="f",
            status="valid",
        ),
    )
    await Scheduler(redis).tick()
    job, bots = await state(job_id)
    assert job.status == "completed" and job.finished_at and job.error is None
    assert set(bots.values()) == {"completed"}
    assert (job.pages_crawled, job.records_extracted) == (1, 1)


async def test_job_waits_for_running_bots_retries_and_leases(user, redis, sent):
    for bots, rows in (
        ([("discovery", "running")], []),
        ([("discovery", "idle")], [{"not_before": utcnow() + timedelta(minutes=1)}]),
        (
            [("discovery", "idle")],
            [{"status": "leased", "lease_expires_at": utcnow() + timedelta(minutes=1)}],
        ),
    ):
        job_id, _ = await make_job(user, bots)
        async with session_scope() as session:
            for bot in await session.scalars(select(Bot).where(Bot.job_id == job_id)):
                bot.heartbeat_at = utcnow()
        await add(*(target(job_id, **row) for row in rows))
        await Scheduler(redis).tick()
        assert (await state(job_id))[0].status == "running"


async def test_job_that_read_nothing_fails_with_the_reason(user, redis, sent):
    job_id, _ = await make_job(user, [("discovery", "idle")])
    await add(
        target(job_id, status="failed", error_class="timeout", error="The server took too long", attempts=3)
    )
    await Scheduler(redis).tick()
    job, _ = await state(job_id)
    assert (job.status, job.error_class, job.error) == ("failed", "timeout", "The server took too long")


async def test_work_for_a_stopped_bot_is_closed_so_the_job_can_finish(user, redis, sent):
    job_id, _ = await make_job(user, [("discovery", "idle"), ("document", "stopped")])
    await add(target(job_id, "document"), CrawledPage(job_id=job_id, url="u", final_url="u", url_hash="h"))
    scheduler = Scheduler(redis)
    await scheduler.tick()
    await scheduler.tick()
    job, _ = await state(job_id)
    assert job.status == "completed"
    async with session_scope() as session:
        row = await session.scalar(select(CrawlTarget).where(CrawlTarget.job_id == job_id))
    assert row.status == "skipped" and "stopped" in row.error


async def test_silent_bot_is_recovered_then_given_up_on(user, redis, sent):
    job_id, [bot_id] = await make_job(user, [("discovery", "running")])
    lease = target(
        job_id, status="leased", bot_id=bot_id, attempts=1, lease_expires_at=utcnow() + timedelta(minutes=5)
    )
    await add(lease)
    scheduler = Scheduler(redis)
    for attempt in range(1, 6):
        async with session_scope() as session:
            bot = await session.get_one(Bot, bot_id)
            if bot.status == BotStatus.FAILED:
                break
            bot.status, bot.run_token, bot.heartbeat_at = (
                BotStatus.RUNNING,
                uuid.uuid4(),
                utcnow() - timedelta(minutes=5),
            )
        await redis.flushdb()
        await scheduler.tick()
    async with session_scope() as session:
        bot = await session.get_one(Bot, bot_id)
        assert (await session.get_one(CrawlTarget, lease.id)).status in ("pending", "skipped")
        logs = list(await session.scalars(select(JobLog.message).where(JobLog.event == "bot.crashed")))
    assert bot.status == "failed" and attempt == 5
    assert bot.restarts == 4 and len(logs) == 4


async def test_only_one_scheduler_leads(redis, database):
    first, second = Scheduler(redis), Scheduler(redis)
    assert await first.lead() and await first.lead()
    assert not await second.lead()


async def test_job_actions_that_make_no_sense_are_refused(user, redis, sent):
    job_id, [bot_id] = await make_job(user, [("discovery", "running")])
    async with session_scope() as session:
        job = await session.get_one(ScrapingJob, job_id)
        with pytest.raises(ValueError, match="not paused"):
            await service.set_job_state(session, job, "resume")
        await service.set_job_state(session, job, "pause")
        with pytest.raises(ValueError, match="already paused"):
            await service.set_job_state(session, job, "pause")
        bot = await session.get_one(Bot, bot_id)
        with pytest.raises(ValueError, match="Resume the job first"):
            await service.set_bot_state(session, bot, "resume")
        await service.set_job_state(session, job, "stop")
        with pytest.raises(ValueError, match="already stopping"):
            await service.set_job_state(session, job, "stop")
        job.status = JobStatus.COMPLETED
        with pytest.raises(ValueError, match="Rerun"):
            await service.set_job_state(session, job, "pause")


async def test_limits_from_the_server_win_over_the_request(user):
    async with session_scope() as session:
        job = await service.create_job(
            session,
            user,
            JobCreate(
                config=JobConfig(
                    start_urls=["example.com"], max_pages=1_000_000, max_concurrency=32, crawl_delay_seconds=0
                )
            ),
        )
    config = JobConfig.model_validate(job.config)
    assert (config.max_pages, config.max_concurrency) == (10_000, 8)
    assert config.start_urls == ["https://example.com"]
    assert job.name.startswith("example.com")


async def test_other_peoples_schemas_and_credentials_cannot_be_used(user, db):
    other = User(email="b@example.com", password_hash="x")
    db.add(other)
    await db.flush()
    schema = ExtractionSchema(
        owner_id=other.id,
        name="s",
        definition=SchemaSpec(fields=[FieldSpec(name="a")]).model_dump(mode="json"),
    )
    credential = Credential(
        owner_id=other.id, name="c", domain="example.com", scheme="bearer", secret_encrypted=b"x"
    )
    db.add_all([schema, credential])
    await db.commit()
    for payload in (
        JobCreate(schema_id=schema.id, config=JobConfig(start_urls=["example.com"])),
        JobCreate(config=JobConfig(start_urls=["example.com"], credential_id=str(credential.id))),
        JobCreate(config=JobConfig(start_urls=["example.com"], credential_id="nonsense")),
        JobCreate(project_id=uuid.uuid4(), config=JobConfig(start_urls=["example.com"])),
    ):
        with pytest.raises(LookupError):
            async with session_scope() as session:
                await service.create_job(session, user, payload)


async def test_storage_round_trip_and_key_safety(tmp_path):
    store = BlobStore(tmp_path)
    key = await store.put(b"hello" * 100, ".html")
    assert await store.put(b"hello" * 100, ".html") == key
    assert await store.get(key) == b"hello" * 100
    for bad in ("../secret", "/etc/passwd", "pages/../../x", "pages"):
        with pytest.raises(ValueError):
            store.path_for(bad)


def test_every_site_has_one_bot_of_each_kind():
    domains = [f"site{n}.test" for n in range(25)]
    members = crew(["discovery", "browser", "api", "validation"], domains)
    for kind in ("discovery", "browser"):
        mine = [m for m in members if m[0].type == kind]
        assert len(mine) == 4
        first, *rest = mine
        named = [d for m in rest for d in m[2]["domains"]]
        assert sorted(first[2]["other_domains"]) == sorted(named) and len(named) == len(set(named)) == 18
    assert [m[0].type for m in members].count("validation") == 1
