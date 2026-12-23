"""The work queue: exact page limits, no double leases, nothing lost in a crash."""

import asyncio
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from omniscrape.db.base import utcnow
from omniscrape.db.models import Bot, CrawlTarget, ScrapingJob, ScrapingProject, User
from omniscrape.db.session import session_scope
from omniscrape.enums import TargetStatus
from omniscrape.orchestration import frontier
from omniscrape.orchestration.frontier import DomainFilter, LeaseLost, NewTarget

pytestmark = pytest.mark.integration


@pytest.fixture
async def job(db):
    user = User(email="a@example.com", password_hash="x")
    db.add(user)
    await db.flush()
    project = ScrapingProject(owner_id=user.id, name="p")
    db.add(project)
    await db.flush()
    job = ScrapingJob(
        owner_id=user.id, project_id=project.id, name="j", config={"start_urls": ["http://a.test/"]}
    )
    db.add(job)
    await db.flush()
    bots = [Bot(job_id=job.id, bot_type="discovery", name=f"b{i}") for i in range(3)]
    db.add_all(bots)
    await db.commit()
    return job.id, [b.id for b in bots]


def pages(count, *, kind="page", domain="a.test", priority=0, start=0, metered=True):
    return [
        NewTarget(
            metered=metered,
            kind=kind,
            url=f"http://{domain}/{kind}/{i}",
            url_hash=uuid.uuid5(uuid.NAMESPACE_URL, f"{domain}{kind}{i}").hex,
            domain=domain,
            priority=priority,
        )
        for i in range(start, start + count)
    ]


async def claim(job_id, bot_id, limit=5, max_pages=1000, kinds=("page",), **kwargs):
    async with session_scope() as session:
        return await frontier.claim(
            session,
            job_id=job_id,
            bot_id=bot_id,
            kinds=kinds,
            limit=limit,
            lease_seconds=60,
            max_pages=max_pages,
            **kwargs,
        )


async def add(job_id, targets):
    async with session_scope() as session:
        return await frontier.add_targets(session, job_id, targets)


async def test_adding_twice_keeps_one_row(job):
    job_id, _ = job
    assert await add(job_id, pages(10)) == 10
    assert await add(job_id, pages(12)) == 2


async def test_a_start_page_that_is_also_in_the_sitemap_keeps_its_depth(job):
    job_id, bots = job
    [seed], [listed] = pages(1, priority=100), pages(1)
    listed.depth = 1
    await add(job_id, [seed, listed])
    [target] = await claim(job_id, bots[0])
    assert (target.depth, target.priority) == (0, 100)


async def test_overlapping_inserts_do_not_deadlock(job):
    job_id, _ = job
    batch = pages(400)
    added = await asyncio.gather(*(add(job_id, batch[i * 20 :] + batch[: i * 20]) for i in range(8)))
    assert sum(added) == 400


async def test_highest_priority_first(job):
    job_id, bots = job
    await add(job_id, pages(3))
    await add(job_id, pages(1, priority=9, start=50))
    assert [t.priority for t in await claim(job_id, bots[0], 4)] == [9, 0, 0, 0]


async def test_parallel_bots_never_share_a_target_and_respect_the_page_limit_exactly(job):
    job_id, bots = job
    await add(job_id, pages(100))

    async def worker(bot_id):
        taken = []
        while batch := await claim(job_id, bot_id, 4, max_pages=37):
            taken += [t.id for t in batch]
            await asyncio.sleep(0)
        return taken

    taken = [t for group in await asyncio.gather(*map(worker, bots)) for t in group]
    assert len(taken) == len(set(taken)) == 37
    async with session_scope() as session:
        skipped = await session.scalar(
            select(func.count()).where(
                CrawlTarget.job_id == job_id, CrawlTarget.status == TargetStatus.SKIPPED
            )
        )
    assert skipped == 63


async def test_rendering_a_fetched_page_is_free_and_retries_do_not_use_the_limit(job):
    job_id, bots = job
    await add(job_id, pages(1) + pages(2, kind="render", metered=False))
    [first] = await claim(job_id, bots[0], 5, max_pages=1)
    async with session_scope() as session:
        await frontier.settle(session, first, bots[0], TargetStatus.PENDING, retry_in=0)
    assert len(await claim(job_id, bots[0], 5, max_pages=1)) == 1  # the retry
    assert len(await claim(job_id, bots[0], 5, max_pages=1, kinds=("render",))) == 2


async def test_pages_that_go_straight_to_the_browser_count(job):
    """With rendering set to "always" there is no first fetch that would count instead."""
    job_id, bots = job
    await add(job_id, pages(9, kind="render"))
    assert len(await claim(job_id, bots[0], 9, max_pages=4, kinds=("render",))) == 4
    assert await claim(job_id, bots[0], 9, max_pages=4, kinds=("render",)) == []


async def test_backoff_hides_a_target_until_it_is_due(job):
    job_id, bots = job
    await add(job_id, pages(1))
    [target] = await claim(job_id, bots[0])
    async with session_scope() as session:
        await frontier.settle(
            session, target, bots[0], TargetStatus.PENDING, error_class="timeout", retry_in=60
        )
    assert await claim(job_id, bots[0]) == []
    async with session_scope() as session:
        stats = await frontier.stats_by_kind(session, job_id)
    assert (stats["page", "a.test"].ready, stats["page", "a.test"].waiting) == (0, 1)


async def test_expired_lease_goes_back_and_the_old_owner_cannot_save(job):
    job_id, bots = job
    await add(job_id, pages(1))
    [target] = await claim(job_id, bots[0])
    async with session_scope() as session:
        await session.execute(update(CrawlTarget).values(lease_expires_at=utcnow() - timedelta(seconds=1)))
        assert await frontier.expire_leases(session, 3) == 1
    [again] = await claim(job_id, bots[1])
    assert again.id == target.id and again.attempts == 2
    with pytest.raises(LeaseLost):
        async with session_scope() as session:
            await frontier.settle(session, target, bots[0], TargetStatus.DONE)


async def test_target_that_keeps_killing_bots_is_failed(job):
    job_id, bots = job
    await add(job_id, pages(1))
    for _ in range(3):
        await claim(job_id, bots[0])
        async with session_scope() as session:
            await session.execute(
                update(CrawlTarget).values(lease_expires_at=utcnow() - timedelta(seconds=1))
            )
            await frontier.expire_leases(session, 3)
    async with session_scope() as session:
        assert await session.scalar(select(CrawlTarget.status)) == TargetStatus.FAILED


async def test_clean_release_does_not_count_as_an_attempt(job):
    job_id, bots = job
    await add(job_id, pages(1))
    await claim(job_id, bots[0])
    async with session_scope() as session:
        assert await frontier.release_bot_leases(session, bots[0]) == 1
        assert await session.scalar(select(CrawlTarget.attempts)) == 0


async def test_each_domain_has_its_own_bot_and_the_first_takes_the_rest(job):
    job_id, bots = job
    await add(job_id, pages(2) + pages(2, domain="b.test") + pages(1, domain="cdn.test"))
    first = await claim(job_id, bots[0], 10, domains=DomainFilter(others=("b.test",)))
    second = await claim(job_id, bots[1], 10, domains=DomainFilter(mine=("b.test",)))
    assert sorted(t.domain for t in first) == ["a.test", "a.test", "cdn.test"]
    assert [t.domain for t in second] == ["b.test", "b.test"]


async def test_each_site_gets_its_part_of_the_pages(job):
    job_id, bots = job
    await add(
        job_id,
        pages(50, domain="big.test", priority=9)
        + pages(6, domain="mid.test")
        + pages(2, domain="small.test"),
    )
    taken = []
    for bot in [bots[0]] * 40:
        batch = await claim(job_id, bot, limit=3, max_pages=30, sites=3)
        for target in batch:
            async with session_scope() as session:
                await frontier.settle(session, target, bot, TargetStatus.DONE)
        taken += [target.domain for target in batch]
    # Ten each at first. The small ones run out, and what they leave goes to the big one.
    assert {name: taken.count(name) for name in set(taken)} == {
        "big.test": 22,
        "mid.test": 6,
        "small.test": 2,
    }
    # The big one stops at its ten until the eight pages of the others are read, in whatever order those come.
    assert taken[:18].count("big.test") == 10


async def test_a_waiting_site_keeps_its_pages(job):
    """The fast bot stops at its part while the pages of the slow one are still to be read."""
    job_id, bots = job
    await add(job_id, pages(50, domain="big.test") + pages(20, domain="slow.test"))
    fast = [
        await claim(job_id, bots[0], limit=4, max_pages=20, sites=2, domains=DomainFilter(mine=("big.test",)))
        for _ in range(6)
    ]
    assert 10 <= sum(map(len, fast)) <= 12 and fast[-1] == []
    slow = [
        await claim(
            job_id, bots[1], limit=4, max_pages=20, sites=2, domains=DomainFilter(mine=("slow.test",))
        )
        for _ in range(6)
    ]
    assert sum(map(len, slow)) >= 8
