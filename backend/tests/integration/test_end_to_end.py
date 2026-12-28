"""Real jobs with real workers: separate worker and scheduler processes, bot processes, PostgreSQL, Redis and the local test website.

Expected values come from the test site's own content module where possible, so a change there can't silently weaken these tests.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
import uuid
from collections import Counter

import httpx
import psutil
import pytest
from sqlalchemy import func, select
from testsite.server import running_site

from omniscrape.contracts import FieldSpec, JobConfig, SchemaSpec
from omniscrape.db.models import (
    Bot,
    CrawledPage,
    CrawlTarget,
    ExportJob,
    ExtractedRecord,
    JobLog,
    ScrapingJob,
    User,
)
from omniscrape.db.session import session_scope
from omniscrape.enums import FINAL_JOB_STATUSES, LIVE_BOT_STATUSES
from omniscrape.orchestration.service import create_job, enqueue_prepare, set_bot_state, set_job_state
from omniscrape.schemas import JobCreate

pytestmark = pytest.mark.integration

JOBS_PROMPT = (
    "Find all publicly listed software engineering job openings on this website. Extract job title, company, location, "
    "salary if available, experience requirements, and application URL."
)


class Stack:
    """The worker and scheduler, as they run in production."""

    def __init__(self) -> None:
        self.processes: dict[str, subprocess.Popen] = {}

    def start(self, name: str) -> None:
        self.processes[name] = subprocess.Popen(
            [sys.executable, "-m", "omniscrape.cli", name.split("#")[0]],
            env={**os.environ, "OMNI_LOG_LEVEL": "WARNING", "OMNI_WORKER_SLOTS": "8"},
        )

    def kill(self, name: str) -> None:
        """Pull the plug: the worker and every bot it runs, with no chance to clean up."""
        process = self.processes.pop(name)
        tree = psutil.Process(process.pid).children(recursive=True)
        process.kill()
        for child in tree:
            try:
                child.kill()
            except psutil.NoSuchProcess:
                pass
        process.wait()

    def stop(self) -> None:
        for process in self.processes.values():
            process.terminate()
        for process in self.processes.values():
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()


@pytest.fixture(scope="module")
def stack(database):
    import redis

    redis.Redis.from_url(os.environ["OMNI_REDIS_URL"]).flushdb()
    stack = Stack()
    stack.start("worker")
    stack.start("scheduler")
    yield stack
    stack.stop()


@pytest.fixture
async def user(stack):
    async with session_scope() as session:
        user = User(email=f"{uuid.uuid4().hex}@example.com", password_hash="x")
        session.add(user)
    return user


async def start(user, url, prompt="", **config) -> uuid.UUID:
    options = {"crawl_delay_seconds": 0, "max_concurrency": 6, **config}
    export = options.pop("project_id", None)
    async with session_scope() as session:
        job = await create_job(
            session,
            user,
            JobCreate(instruction=prompt, project_id=export, config=JobConfig(start_urls=[url], **options)),
        )
    enqueue_prepare(job.id)
    return job.id


async def get(job_id) -> ScrapingJob:
    async with session_scope() as session:
        return await session.get_one(ScrapingJob, job_id)


async def wait_until(check, timeout=60, message="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (value := await check()) is not None and value is not False:
            return value
        await asyncio.sleep(0.2)
    raise AssertionError(f"Timed out waiting for {message}")


async def finished(job_id, timeout=90) -> ScrapingJob:
    async def check():
        job = await get(job_id)
        return job if job.status in FINAL_JOB_STATUSES else None

    try:
        return await wait_until(check, timeout, "the job to finish")
    except AssertionError:
        async with session_scope() as session:
            lines = await session.scalars(
                select(JobLog.message).where(JobLog.job_id == job_id).order_by(JobLog.seq.desc()).limit(25)
            )
            bots = (
                await session.execute(
                    select(Bot.name, Bot.status, Bot.current_task, Bot.error).where(Bot.job_id == job_id)
                )
            ).all()
        raise AssertionError(
            "The job did not finish.\n" + "\n".join(map(str, bots)) + "\n" + "\n".join(reversed(list(lines)))
        ) from None


async def records(job_id, status="valid", record_type=None) -> list[ExtractedRecord]:
    async with session_scope() as session:
        query = select(ExtractedRecord).where(ExtractedRecord.job_id == job_id)
        if status:
            query = query.where(ExtractedRecord.status == status)
        if record_type:
            query = query.where(ExtractedRecord.record_type == record_type)
        return list(await session.scalars(query))


async def targets(job_id) -> dict[str, CrawlTarget]:
    async with session_scope() as session:
        return {
            t.url.split("/", 3)[-1]: t
            for t in await session.scalars(select(CrawlTarget).where(CrawlTarget.job_id == job_id))
        }


# ---------------------------------------------------------------- what people came for


async def test_job_openings_from_a_sentence(user, site):
    """The example from the specification: a sentence in, one clean record per opening out."""
    job_id = await start(
        user, f"{site}/jobs", JOBS_PROMPT, max_pages=60, max_depth=2, include_patterns=["*/jobs*"]
    )
    job = await finished(job_id)
    assert job.status == "completed", job.error
    assert job.plan["extraction_schema"]["entity"] == "job_opening"
    found = await records(job_id, record_type="job_opening")
    from testsite.content import JOBS

    expected = {(j.title, j.company.name) for j in JOBS}
    names = {f["name"] for f in job.plan["extraction_schema"]["fields"]}
    title = "job_title" if "job_title" in names else "title"
    got = Counter((r.data.get(title), r.data.get("company")) for r in found)
    assert set(got) == expected
    assert sum(got.values()) == len(JOBS), (
        "each opening once, although list, detail page and JSON-LD all mention it"
    )
    assert sum(1 for r in found if r.data.get("location")) == len(JOBS)
    assert sum(1 for r in found if r.data.get("experience_requirements")) >= len(JOBS) * 0.8
    assert all(
        str(r.data["application_url"]).startswith("http") for r in found if r.data.get("application_url")
    )
    assert sum(1 for r in found if r.data.get("application_url")) == len(JOBS)
    assert {"discovery", "structured_data", "validation"} <= {b for b in job.plan["bot_types"]}


async def test_explicit_selectors(user, site):
    async with httpx.AsyncClient() as client:
        html = (await client.get(f"{site}/tables")).text
    assert "<table" in html
    schema = SchemaSpec(
        entity="link",
        item_selector="//a[@href]",
        fields=[
            FieldSpec(name="label", selector=".", required=True),
            FieldSpec(name="address", selector=".", attribute="href", type="url"),
        ],
    )
    job_id = await start(
        user, f"{site}/tables", extraction_schema=schema, max_depth=0, bot_types=["discovery", "validation"]
    )
    assert (await finished(job_id)).status == "completed"
    found = await records(job_id, status=None)
    assert found and {r.method for r in found} == {"selectors"}


async def test_api_pagination_and_auth(user, site):
    job_id = await start(
        user, f"{site}/api/v1/listings", bot_types=["api", "validation"], data_types=["api"], max_pages=50
    )
    job = await finished(job_id)
    assert job.status == "completed", job.error
    async with httpx.AsyncClient() as client:
        first = (await client.get(f"{site}/api/v1/listings")).json()
    total = (
        first.get("total") or first.get("meta", {}).get("total") or first.get("pagination", {}).get("total")
    )
    assert len(await records(job_id)) == total


async def test_a_linked_data_file_is_read_and_a_page_about_one_is_a_page(user, site):
    job_id = await start(user, f"{site}/data", "everything", max_depth=1)
    job = await finished(job_id)
    assert job.status == "completed", job.error
    stations = {r.data["name"]: r.data["platforms"] for r in await records(job_id) if "platforms" in r.data}
    assert stations == {f"Station {n}": n for n in range(1, 6)}
    async with session_scope() as session:
        rows = await session.execute(
            select(CrawledPage.url, CrawledPage.title).where(CrawledPage.job_id == job_id)
        )
        titles = {url.removeprefix(site): title for url, title in rows}
    assert titles["/data/stations.json"] == "JSON data" and titles["/data/package.json"] == "package.json"


async def test_numbers_beyond_64_bits_are_saved_and_exported(user, site):
    job_id = await start(
        user,
        f"{site}/api/v1/coins",
        bot_types=["api", "validation"],
        data_types=["api"],
        output_format="json",
        export_on_finish=True,
    )
    job = await finished(job_id)
    assert job.status == "completed", job.error
    found = {r.data["id"]: r.data["total_supply"] for r in await records(job_id)}
    assert str(found["pepe"]) == "420690000000000000000000" and float(found["wei"]) == 1.2345e27
    assert found["bit"] == 21000000

    async def export():
        async with session_scope() as session:
            row = await session.scalar(select(ExportJob).where(ExportJob.job_id == job_id))
        return row if row and row.status in ("completed", "failed") else None

    row = await wait_until(export, 30, "the export")
    assert row.status == "completed" and row.record_count == 3, row.error


async def test_documents(user, site):
    job_id = await start(
        user,
        f"{site}/docs/",
        bot_types=["discovery", "document", "validation"],
        data_types=["documents"],
        max_depth=1,
        include_patterns=["*/docs/*"],
    )
    job = await finished(job_id)
    assert job.status == "completed", job.error
    documents = await records(job_id, record_type="document")
    kinds = {r.source_url.rsplit(".", 1)[-1] for r in documents}
    assert {"pdf", "csv", "xlsx", "docx", "pptx", "txt", "md"} <= kinds
    assert await records(job_id, record_type="table_row")


@pytest.mark.browser
async def test_javascript_app_uses_the_browser(user, site):
    job_id = await start(
        user, f"{site}/spa", "Extract the title, district, area and monthly rent of every space", max_depth=0
    )
    job = await finished(job_id)
    assert job.status == "completed", job.error
    assert "browser" in job.plan["bot_types"]
    async with session_scope() as session:
        methods = set(await session.scalars(select(CrawledPage.method).where(CrawledPage.job_id == job_id)))
    assert "browser" in methods
    assert len(await records(job_id)) >= 5


@pytest.mark.browser
async def test_infinite_scroll_reaches_the_end(user, site):
    job_id = await start(user, f"{site}/infinite", bot_types=["discovery", "browser", "validation"], data_types=["custom"], max_depth=0, max_scrolls=30,
                         extraction_schema=SchemaSpec(entity="notice", fields=[FieldSpec(name="text", required=True, identity=True), FieldSpec(name="category"), FieldSpec(name="author", identity=True), FieldSpec(name="date", type="date")]))  # fmt: skip
    job = await finished(job_id)
    assert job.status == "completed", job.error
    assert len(await records(job_id, status=None)) == 60
    assert not await records(job_id, status="invalid")


async def test_media_with_captions(user, site):
    job_id = await start(
        user,
        f"{site}/gallery",
        bot_types=["discovery", "media", "validation"],
        data_types=["media"],
        max_depth=0,
        probe_media=True,
    )
    assert (await finished(job_id)).status == "completed"
    found = await records(job_id)
    assert {"image", "video", "audio"} <= {r.record_type for r in found}
    assert any(r.data.get("alt") or r.data.get("alt_text") for r in found if r.record_type == "image")
    assert any(r.data.get("width") for r in found if r.record_type == "image")
    assert "transcript" in str([r.data for r in found if r.record_type == "video"])


# ---------------------------------------------------------------- behaving well


async def test_robots_txt_is_obeyed(user, site):
    async with httpx.AsyncClient() as client:
        await client.post(f"{site}/_reset")
        job_id = await start(
            user,
            f"{site}/",
            bot_types=["discovery", "validation"],
            data_types=["articles"],
            max_depth=2,
            max_pages=80,
        )
        assert (await finished(job_id)).status == "completed"
        hits = (await client.get(f"{site}/_stats")).json()
    assert "/private/secret" not in str(hits)


async def test_restricted_pages_are_reported_not_bypassed(user, site):
    for path, reason in (("captcha", "captcha"), ("login-wall", "auth_required"), ("paywall", "paywall")):
        job = await finished(
            await start(user, f"{site}/{path}", bot_types=["discovery", "validation"], max_depth=0)
        )
        assert (job.status, job.error_class) == ("failed", reason), path


@pytest.mark.parametrize(("path", "reason"), [("fortress", "captcha"), ("refusing", "refused")])
async def test_a_site_that_keeps_turning_bots_away_is_left_alone(user, site, path, reason):
    """A check is never solved in the browser, and after a few refusals the other pages aren't asked for."""
    async with httpx.AsyncClient() as client:
        await client.post(f"{site}/_reset")
        job_id = await start(
            user,
            f"{site}/{path}",
            bot_types=["discovery", "browser", "validation"],
            include_patterns=[f"{site}/{path}*"],
            use_sitemap=False,
            max_depth=1,
            max_pages=100,
            max_concurrency=2,
        )
        job = await finished(job_id)
        hits = (await client.get(f"{site}/_stats")).json()["hits"]
    assert job.status == "completed"
    states = Counter(t.status for t in (await targets(job_id)).values())
    asked = [page for page in hits if page.startswith(f"/{path}/")]
    assert 5 <= len(asked) <= 8 and all(hits[page] == 1 for page in asked)
    assert states["blocked"] == len(asked) and states["skipped"] == 40 - len(asked)
    assert "/_check/script.js" not in hits
    assert job.error_class == reason and "closed to bots" in job.error


async def test_redirect_to_a_private_address_is_refused(user, site):
    job_id = await start(
        user, f"{site}/", bot_types=["discovery", "validation"], max_depth=0, use_sitemap=False
    )
    await finished(job_id)
    job = await finished(
        await start(
            user,
            f"{site}/redirect?to=http://169.254.169.254/latest/meta-data/",
            bot_types=["discovery", "validation"],
            max_depth=0,
        )
    )
    assert job.status == "failed"
    assert job.error_class in ("ssrf_blocked", "out_of_scope")
    job = await finished(
        await start(
            user,
            f"{site}/redirect?to=http://169.254.169.254/latest/meta-data/",
            bot_types=["discovery", "validation"],
            max_depth=0,
            allowed_domains=["169.254.169.254", "127.0.0.1"],
        )
    )
    assert (job.status, job.error_class) == ("failed", "ssrf_blocked")


async def test_flaky_server_is_retried(user, site):
    job_id = await start(
        user,
        f"{site}/flaky?key={uuid.uuid4().hex}&fail=2",
        bot_types=["discovery", "validation"],
        max_depth=0,
        data_types=["articles"],
    )
    job = await finished(job_id)
    assert job.pages_crawled == 1, job.error


async def test_page_limit(user, site):
    job_id = await start(
        user,
        f"{site}/",
        bot_types=["discovery", "validation"],
        data_types=["articles"],
        max_pages=7,
        max_depth=3,
    )
    assert (await finished(job_id)).pages_crawled <= 7


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS has no address but 127.0.0.1 on its loopback")
async def test_every_site_of_a_long_list_gets_its_turn(user, database):
    """Twelve sites, 48 pages. None is starved by the ones before it, and all records are checked at the end."""
    with running_site("0.0.0.0") as served:
        port = served.rsplit(":", 1)[1]
        urls = [f"http://127.0.1.{n}:{port}/products" for n in range(1, 13)]
        async with session_scope() as session:
            config = JobConfig(start_urls=urls, max_pages=48, crawl_delay_seconds=0, use_sitemap=False)
            job = await create_job(session, user, JobCreate(instruction="", config=config))
        enqueue_prepare(job.id)
        done = await finished(job.id, timeout=120)
    assert done.status == "completed"
    async with session_scope() as session:
        read = dict(
            (
                await session.execute(
                    select(CrawlTarget.domain, func.count())
                    .where(CrawlTarget.job_id == job.id, CrawlTarget.metered, CrawlTarget.attempts > 0)
                    .group_by(CrawlTarget.domain)
                )
            ).all()
        )
        bots = (await session.scalars(select(Bot).where(Bot.job_id == job.id))).all()
    assert len(read) == 12 and min(read.values()) >= 3 and sum(read.values()) <= 48, read
    assert sum(b.bot_type == "discovery" for b in bots) == 4
    assert await records(job.id, status="raw") == [] and await records(job.id)


async def test_incremental_crawl_skips_unchanged_pages(user, site):
    options = {
        "bot_types": ["discovery", "validation"],
        "data_types": ["articles"],
        "max_pages": 12,
        "max_depth": 1,
        "include_patterns": ["*/blog*"],
    }
    first = await finished(await start(user, f"{site}/blog", **options))
    assert first.records_extracted > 0
    second = await finished(await start(user, f"{site}/blog", incremental=True, **options))
    assert (second.status, second.records_extracted) == ("completed", 0)
    async with session_scope() as session:
        states = dict(
            (
                await session.execute(
                    select(CrawledPage.change_status, func.count())
                    .where(CrawledPage.job_id == second.id)
                    .group_by(CrawledPage.change_status)
                )
            ).all()
        )
    assert set(states) == {"unchanged"}


# ---------------------------------------------------------------- control and recovery


async def test_several_bots_at_the_same_time(user, site):
    job_id = await start(
        user,
        f"{site}/",
        max_pages=60,
        max_depth=2,
        bot_types=["discovery", "structured_data", "media", "document", "api", "validation"],
        data_types=["articles", "tables", "structured", "media", "documents", "api"],
        crawl_delay_seconds=0.02,
    )

    async def several_running():
        async with session_scope() as session:
            running = await session.scalar(
                select(func.count()).where(Bot.job_id == job_id, Bot.status == "running")
            )
        return running >= 4

    await wait_until(several_running, 30, "four bots to run together")
    job = await finished(job_id, 120)
    assert job.status == "completed"
    async with session_scope() as session:
        bots = list(await session.scalars(select(Bot).where(Bot.job_id == job_id)))
        assert (
            await session.scalar(
                select(func.count()).where(
                    CrawlTarget.job_id == job_id, CrawlTarget.status.in_(("pending", "leased"))
                )
            )
            == 0
        )
        assert (
            await session.scalar(
                select(func.count()).where(ExtractedRecord.job_id == job_id, ExtractedRecord.status == "raw")
            )
            == 0
        )
    assert {b.status for b in bots} == {"completed"}
    assert all(b.active_seconds > 0 for b in bots)
    assert sum(b.records_extracted for b in bots if b.bot_type != "validation") > 50


async def live_bots(job_id):
    async with session_scope() as session:
        return list(
            await session.scalars(select(Bot).where(Bot.job_id == job_id, Bot.status.in_(LIVE_BOT_STATUSES)))
        )


SLOW = {
    "bot_types": ["discovery", "validation"],
    "data_types": ["articles"],
    "max_pages": 40,
    "max_depth": 3,
    "crawl_delay_seconds": 0.25,
    "max_concurrency": 2,
}


async def crawled(job_id, at_least):
    async def check():
        async with session_scope() as session:
            return (
                await session.scalar(select(func.count()).where(CrawledPage.job_id == job_id)) or 0
            ) >= at_least

    await wait_until(check, 40, f"{at_least} pages")


async def test_pause_resume_and_stop(user, site):
    job_id = await start(user, f"{site}/", **SLOW)
    await crawled(job_id, 4)
    async with session_scope() as session:
        await set_job_state(session, await session.get_one(ScrapingJob, job_id), "pause")

    async def paused():
        return (await get(job_id)).status == "paused" and not await live_bots(job_id)

    await wait_until(paused, 20, "the job to pause")
    async with session_scope() as session:
        before = await session.scalar(select(func.count()).where(CrawledPage.job_id == job_id))
        assert (
            await session.scalar(
                select(func.count()).where(CrawlTarget.job_id == job_id, CrawlTarget.status == "leased")
            )
            == 0
        )
    await asyncio.sleep(2)
    async with session_scope() as session:
        assert await session.scalar(select(func.count()).where(CrawledPage.job_id == job_id)) == before
        await set_job_state(session, await session.get_one(ScrapingJob, job_id), "resume")
    await crawled(job_id, before + 3)
    async with session_scope() as session:
        await set_job_state(session, await session.get_one(ScrapingJob, job_id), "stop")
    job = await finished(job_id, 20)
    assert job.status == "stopped"
    assert job.pages_crawled < 40


async def test_one_bot_can_be_paused_while_others_work(user, site):
    job_id = await start(
        user,
        f"{site}/jobs",
        bot_types=["discovery", "structured_data", "validation"],
        data_types=["structured", "articles"],
        max_pages=12,
        max_depth=1,
        crawl_delay_seconds=0.2,
    )

    async def structured():
        async with session_scope() as session:
            return await session.scalar(
                select(Bot).where(Bot.job_id == job_id, Bot.bot_type == "structured_data")
            )

    bot = await wait_until(structured, 20, "the bot")
    async with session_scope() as session:
        await set_bot_state(session, await session.get_one(Bot, bot.id), "pause")
    await crawled(job_id, 8)
    await asyncio.sleep(3)
    assert (await structured()).status == "paused"
    assert (await get(job_id)).status == "running", "the paused bot still has work"
    async with session_scope() as session:
        await set_bot_state(session, await session.get_one(Bot, bot.id), "resume")
    assert (await finished(job_id)).status == "completed"
    assert await records(job_id, record_type="structured")


async def test_killed_bot_process_is_restarted_and_nothing_is_lost_or_doubled(user, site):
    job_id = await start(user, f"{site}/", **SLOW)
    await crawled(job_id, 4)
    [bot] = [b for b in await live_bots(job_id) if b.bot_type == "discovery"]
    victims = [
        p for p in psutil.process_iter(["cmdline"]) if str(bot.id) in " ".join(p.info["cmdline"] or [])
    ]
    assert len(victims) == 1
    victims[0].send_signal(signal.SIGKILL)
    job = await finished(job_id, 90)
    assert job.status == "completed"
    async with session_scope() as session:
        assert (await session.get_one(Bot, bot.id)).restarts == 1
        doubled = (
            await session.execute(
                select(CrawledPage.url)
                .where(CrawledPage.job_id == job_id)
                .group_by(CrawledPage.url)
                .having(func.count() > 1)
            )
        ).all()
        events = set(await session.scalars(select(JobLog.event).where(JobLog.job_id == job_id)))
    assert doubled == []
    assert "bot.crashed" in events


async def test_lost_worker_is_replaced(user, site, stack, monkeypatch):
    """The machine disappears mid-crawl. Another worker finishes the job."""
    job_id = await start(user, f"{site}/", **SLOW)
    await crawled(job_id, 4)
    stack.kill("worker")
    stack.start("worker")
    job = await finished(job_id, 120)
    assert job.status == "completed"
    assert job.pages_crawled >= 20


async def test_export_on_finish(user, site):
    job_id = await start(
        user,
        f"{site}/tables",
        bot_types=["discovery", "validation"],
        data_types=["tables"],
        max_depth=0,
        output_format="csv",
        export_on_finish=True,
    )
    await finished(job_id)

    async def export():
        async with session_scope() as session:
            row = await session.scalar(select(ExportJob).where(ExportJob.job_id == job_id))
        return row if row and row.status in ("completed", "failed") else None

    row = await wait_until(export, 30, "the export")
    assert row.status == "completed", row.error
    assert row.record_count == len(await records(job_id)) > 0


async def test_a_feed_a_file_and_a_page_in_one_job(user, site):
    """Nobody chose bots, so there has to be one for each of the three, whichever comes first."""
    urls = [f"{site}/products", f"{site}/feed.xml", f"{site}/docs/data.csv"]
    async with session_scope() as session:
        config = JobConfig(start_urls=urls, max_depth=0, crawl_delay_seconds=0, use_sitemap=False)
        job = await create_job(session, user, JobCreate(instruction="", config=config))
    enqueue_prepare(job.id)
    assert (await finished(job.id)).status == "completed"
    states = {t.url: (t.status, t.error) for t in (await targets(job.id)).values()}
    assert {states[url] for url in urls} == {("done", None)}, states
    kinds = Counter(r.record_type for r in await records(job.id))
    assert kinds["feed_item"] >= 5 and kinds["table_row"] >= 5, kinds
