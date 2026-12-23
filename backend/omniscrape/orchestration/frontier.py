"""The job's work queue, stored in crawl_targets.

A bot leases rows, works on them and settles them in the same transaction as its results. A crashed bot's leases
expire and the rows go back to pending, so nothing is lost and nothing is saved twice.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import Integer, and_, bindparam, case, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.db.base import utcnow
from omniscrape.db.models import CrawlTarget
from omniscrape.enums import TargetStatus

OPEN = (TargetStatus.PENDING, TargetStatus.LEASED)


class LeaseLost(Exception):
    """Another bot owns this target now. Drop the result."""


@dataclass(slots=True)
class NewTarget:
    kind: str
    url: str  # normalized
    url_hash: str
    domain: str
    depth: int = 0
    priority: int = 0
    page_id: uuid.UUID | None = None
    metered: bool = True  # costs one page of the limit. Not for work on a page that was already fetched
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DomainFilter:
    """Which domains a bot works on. A catch-all bot takes everything its siblings don't."""

    mine: tuple[str, ...] = ()
    others: tuple[str, ...] = ()

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> DomainFilter:
        return cls(tuple(config.get("domains", ())), tuple(config.get("other_domains", ())))

    def clause(self) -> Any:
        if self.others:
            return CrawlTarget.domain.not_in(self.others)
        if self.mine:
            return CrawlTarget.domain.in_(self.mine)
        return None


async def add_targets(session: AsyncSession, job_id: uuid.UUID, targets: Sequence[NewTarget]) -> int:
    """Insert targets that are not known yet. Returns how many were new."""
    if not targets:
        return 0
    unique: dict[tuple[str, str], NewTarget] = {}
    for target in targets:
        known = unique.setdefault((target.kind, target.url_hash), target)
        # The same address can arrive twice, say as a start page and from the sitemap. Keep its best position.
        known.depth, known.priority = min(known.depth, target.depth), max(known.priority, target.priority)
    added = 0
    # Sorted so that two bots inserting overlapping sets can't deadlock on the unique index.
    ordered = [unique[key] for key in sorted(unique)]
    now = utcnow()
    for start in range(0, len(ordered), 500):
        rows = [
            {
                "id": uuid.uuid4(),
                "job_id": job_id,
                "kind": t.kind,
                "url": t.url,
                "url_hash": t.url_hash,
                "domain": t.domain,
                "depth": t.depth,
                "priority": t.priority,
                "page_id": t.page_id,
                "metered": t.metered,
                "meta": t.meta,
                "created_at": now,
                "updated_at": now,
            }
            for t in ordered[start : start + 500]
        ]
        statement = (
            insert(CrawlTarget)
            .on_conflict_do_nothing(index_elements=["job_id", "kind", "url_hash"])
            .returning(CrawlTarget.id)
        )
        added += len((await session.execute(statement, rows)).all())
    return added


async def metered_used(session: AsyncSession, job_id: uuid.UUID) -> int:
    return (
        await session.scalar(
            select(func.count()).where(
                CrawlTarget.job_id == job_id, CrawlTarget.metered, CrawlTarget.attempts > 0
            )
        )
        or 0
    )


async def _parts_left(session: AsyncSession, job_id: uuid.UUID, share: int) -> dict[str, int]:
    """How many pages each site may still take of its part. Empty when nobody has to wait for anybody."""
    open_now = CrawlTarget.status.in_((TargetStatus.PENDING, TargetStatus.LEASED))
    counts = (
        await session.execute(
            select(
                CrawlTarget.domain,
                func.count().filter(CrawlTarget.metered, CrawlTarget.attempts > 0).label("used"),
                # Also a page that is only being rendered: the links to the next ones may still be in it.
                func.count().filter(open_now).label("open"),
            )
            .where(CrawlTarget.job_id == job_id)
            .group_by(CrawlTarget.domain)
        )
    ).all()
    if not any(row.used < share and row.open for row in counts):
        return {}
    return {row.domain: share - row.used for row in counts if row.used < share}


def _within_parts(conditions: list[Any], left: dict[str, int]) -> Any:
    """The best new targets of each site, as many as its part still allows."""
    ranked = (
        select(
            CrawlTarget.id,
            CrawlTarget.domain,
            func.row_number()
            .over(
                partition_by=CrawlTarget.domain,
                order_by=(CrawlTarget.priority.desc(), CrawlTarget.created_at, CrawlTarget.id),
            )
            .label("place"),
        )
        .where(*conditions, CrawlTarget.metered, CrawlTarget.attempts == 0, CrawlTarget.domain.in_(left))
        .subquery()
    )
    return select(ranked.c.id).where(
        or_(*(and_(ranked.c.domain == domain, ranked.c.place <= count) for domain, count in left.items()))
    )


def _untried(conditions: list[Any], limit: int) -> Any:
    """The best targets that have not been counted yet."""
    return (
        select(CrawlTarget.id)
        .where(*conditions, CrawlTarget.metered, CrawlTarget.attempts == 0)
        .order_by(CrawlTarget.priority.desc(), CrawlTarget.created_at, CrawlTarget.id)
        .limit(limit)
    )


async def claim(
    session: AsyncSession,
    *,
    job_id: uuid.UUID,
    bot_id: uuid.UUID,
    kinds: Collection[str],
    limit: int,
    lease_seconds: float,
    max_pages: int,
    domains: DomainFilter = DomainFilter(),
    sites: int = 1,
) -> list[CrawlTarget]:
    """Lease up to `limit` targets, best first. The caller commits.

    With several `sites`, each is entitled to an equal part of the pages. What one of them doesn't need goes to the others.
    """
    conditions = [
        CrawlTarget.job_id == job_id,
        CrawlTarget.kind.in_(tuple(kinds)),
        CrawlTarget.status == TargetStatus.PENDING,
        or_(CrawlTarget.not_before.is_(None), CrawlTarget.not_before <= func.now()),
    ]
    if (clause := domains.clause()) is not None:
        conditions.append(clause)
    # One claim at a time per job, so parallel bots can't overshoot the page limit together.
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(str(job_id), 0))))
    remaining = max_pages - await metered_used(session, job_id)
    if sites > 1 and (left := await _parts_left(session, job_id, max(1, max_pages // sites))):
        conditions.append(
            or_(
                CrawlTarget.attempts > 0,
                ~CrawlTarget.metered,
                CrawlTarget.id.in_(_within_parts([*conditions], left)),
            )
        )
    if remaining < limit:
        # Close to the limit. Targets that were tried before are already counted, so a retry is always allowed.
        conditions.append(
            or_(
                CrawlTarget.attempts > 0,
                ~CrawlTarget.metered,
                CrawlTarget.id.in_(_untried([*conditions], max(remaining, 0))),
            )
        )
    if remaining <= 0:
        await session.execute(
            update(CrawlTarget)
            .where(
                CrawlTarget.job_id == job_id,
                CrawlTarget.metered,
                CrawlTarget.status == TargetStatus.PENDING,
                CrawlTarget.attempts == 0,
            )
            .values(
                status=TargetStatus.SKIPPED,
                error="The page limit was reached before this one",
                updated_at=func.now(),
            )
        )
    picked = (
        select(CrawlTarget.id)
        .where(*conditions)
        .order_by(CrawlTarget.priority.desc(), CrawlTarget.created_at, CrawlTarget.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
        .cte("picked")
    )
    leased = await session.scalars(
        update(CrawlTarget)
        .where(CrawlTarget.id == picked.c.id)
        .values(
            status=TargetStatus.LEASED,
            bot_id=bot_id,
            attempts=CrawlTarget.attempts + 1,
            lease_expires_at=func.now() + timedelta(seconds=lease_seconds),
            updated_at=func.now(),
        )
        .returning(CrawlTarget),
        execution_options={"synchronize_session": False, "populate_existing": True},
    )
    return sorted(leased, key=lambda t: (-t.priority, t.created_at))


async def settle(
    session: AsyncSession,
    target: CrawlTarget,
    bot_id: uuid.UUID,
    status: TargetStatus,
    *,
    error_class: str | None = None,
    error: str | None = None,
    retry_in: float | None = None,
) -> None:
    """End a lease. Raises LeaseLost, and so rolls back the caller's work, when the lease is no longer held."""
    values: dict[str, Any] = {
        "status": status,
        "bot_id": bot_id,
        "lease_expires_at": None,
        "error_class": error_class,
        "error": error[:2000] if error else None,
        "updated_at": func.now(),
    }
    if retry_in is not None:
        values |= {"status": TargetStatus.PENDING, "not_before": func.now() + timedelta(seconds=retry_in)}
    result = await session.execute(
        update(CrawlTarget)
        .where(
            CrawlTarget.id == target.id,
            CrawlTarget.bot_id == bot_id,
            CrawlTarget.status == TargetStatus.LEASED,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise LeaseLost(target.url)


async def reassign(session: AsyncSession, target: CrawlTarget, bot_id: uuid.UUID, new: NewTarget) -> None:
    """Move a target to another kind of work. It stays one row, so it still costs one page of the limit."""
    known = await session.scalar(
        select(CrawlTarget.id).where(
            CrawlTarget.job_id == target.job_id,
            CrawlTarget.kind == new.kind,
            CrawlTarget.url_hash == new.url_hash,
        )
    )
    if known:
        await settle(session, target, bot_id, TargetStatus.DONE)
        return
    result = await session.execute(
        update(CrawlTarget)
        .where(
            CrawlTarget.id == target.id,
            CrawlTarget.bot_id == bot_id,
            CrawlTarget.status == TargetStatus.LEASED,
        )
        .values(
            kind=new.kind,
            meta=new.meta,
            status=TargetStatus.PENDING,
            bot_id=None,
            lease_expires_at=None,
            updated_at=func.now(),
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise LeaseLost(target.url)


async def release_bot_leases(session: AsyncSession, bot_id: uuid.UUID, *, count_attempt: bool = False) -> int:
    """Give back everything a bot holds. A clean pause doesn't count as an attempt; a crash does."""
    attempts = CrawlTarget.attempts if count_attempt else func.greatest(CrawlTarget.attempts - 1, 0)
    result = await session.execute(
        update(CrawlTarget)
        .where(CrawlTarget.bot_id == bot_id, CrawlTarget.status == TargetStatus.LEASED)
        .values(
            status=TargetStatus.PENDING,
            attempts=attempts,
            bot_id=None,
            lease_expires_at=None,
            updated_at=func.now(),
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount  # type: ignore[attr-defined]


async def extend_leases(session: AsyncSession, bot_id: uuid.UUID, lease_seconds: float) -> None:
    await session.execute(
        update(CrawlTarget)
        .where(CrawlTarget.bot_id == bot_id, CrawlTarget.status == TargetStatus.LEASED)
        .values(lease_expires_at=func.now() + timedelta(seconds=lease_seconds))
        .execution_options(synchronize_session=False)
    )


async def expire_leases(session: AsyncSession, max_attempts: int) -> int:
    """Return overdue leases to the queue, or fail them once they have used every attempt."""
    exhausted = CrawlTarget.attempts >= bindparam("max_attempts", max_attempts, Integer)
    result = await session.execute(
        update(CrawlTarget)
        .where(CrawlTarget.status == TargetStatus.LEASED, CrawlTarget.lease_expires_at < func.now())
        .values(
            status=case((exhausted, TargetStatus.FAILED.value), else_=TargetStatus.PENDING.value),
            error_class=case((exhausted, "internal"), else_=None),
            error=case((exhausted, "The bot stopped responding while working on this"), else_=None),
            bot_id=None,
            lease_expires_at=None,
            updated_at=func.now(),
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount  # type: ignore[attr-defined]


async def skip_kinds(
    session: AsyncSession, job_id: uuid.UUID, *, keep_kinds: Collection[str], reason: str
) -> int:
    """Close pending work that no remaining bot can do, so the job can finish."""
    result = await session.execute(
        update(CrawlTarget)
        .where(
            CrawlTarget.job_id == job_id,
            CrawlTarget.status == TargetStatus.PENDING,
            CrawlTarget.kind.not_in(tuple(keep_kinds) or ("",)),
        )
        .values(status=TargetStatus.SKIPPED, error=reason, updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    return result.rowcount  # type: ignore[attr-defined]


async def skip_domain(
    session: AsyncSession, job_id: uuid.UUID, domain: str, *, kinds: Collection[str], reason: str
) -> int:
    """Close pending work on one site, for a site that does not want this visitor."""
    result = await session.execute(
        update(CrawlTarget)
        .where(
            CrawlTarget.job_id == job_id,
            CrawlTarget.domain == domain,
            CrawlTarget.status == TargetStatus.PENDING,
            CrawlTarget.kind.in_(tuple(kinds)),
        )
        .values(status=TargetStatus.SKIPPED, error=reason, updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    return result.rowcount  # type: ignore[attr-defined]


@dataclass(slots=True)
class KindStats:
    ready: int = 0  # pending and due now
    waiting: int = 0  # pending, backing off
    leased: int = 0
    finished: int = 0


async def stats_by_kind(session: AsyncSession, job_id: uuid.UUID) -> dict[tuple[str, str], KindStats]:
    """Work counts per (kind, domain)."""
    due = or_(CrawlTarget.not_before.is_(None), CrawlTarget.not_before <= func.now())
    pending = CrawlTarget.status == TargetStatus.PENDING
    rows = await session.execute(
        select(
            CrawlTarget.kind,
            CrawlTarget.domain,
            func.count().filter(pending, due),
            func.count().filter(pending, ~due),
            func.count().filter(CrawlTarget.status == TargetStatus.LEASED),
            func.count().filter(CrawlTarget.status.not_in(OPEN)),
        )
        .where(CrawlTarget.job_id == job_id)
        .group_by(CrawlTarget.kind, CrawlTarget.domain)
    )
    return {(kind, domain): KindStats(*counts) for kind, domain, *counts in rows}


async def open_work(session: AsyncSession, job_id: uuid.UUID) -> bool:
    """Is anything pending or in progress, including records waiting for validation?"""
    return bool(
        await session.scalar(
            text(
                "select exists(select 1 from crawl_targets where job_id = :job and status in ('pending','leased'))"
                " or exists(select 1 from extracted_records where job_id = :job and status = 'raw')"
            ).bindparams(bindparam("job", job_id))
        )
    )


__all__ = [
    "OPEN",
    "DomainFilter",
    "KindStats",
    "LeaseLost",
    "NewTarget",
    "add_targets",
    "claim",
    "expire_leases",
    "extend_leases",
    "metered_used",
    "open_work",
    "reassign",
    "release_bot_leases",
    "settle",
    "skip_kinds",
    "stats_by_kind",
]
