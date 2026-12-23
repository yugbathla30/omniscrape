"""Turn a new job into bots and work: look at the site, plan, create the crew, seed the frontier."""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Iterable, Sequence
from typing import Any

import structlog
from sqlalchemy import select, update

from omniscrape.bots.registry import BotSpec, spec_for
from omniscrape.config import get_settings
from omniscrape.contracts import AuthSpec, ExtractionPlan, JobConfig, SiteProfile
from omniscrape.db.base import utcnow
from omniscrape.db.models import Bot, BotAssignment, Credential, ScrapingJob, WebsiteProfile
from omniscrape.db.session import session_scope
from omniscrape.detection.engine import discover_sitemaps, inspect_site
from omniscrape.enums import BotType, DesiredState, ErrorClass, JobStatus, TargetKind
from omniscrape.errors import OmniError
from omniscrape.extraction.documents import is_document_url
from omniscrape.llm.base import get_provider
from omniscrape.net.fetcher import SafeFetcher
from omniscrape.net.urls import UrlScope, normalize_url, registrable_domain
from omniscrape.orchestration.broker import enqueue_bot
from omniscrape.orchestration.events import log_event, publish
from omniscrape.orchestration.frontier import add_targets
from omniscrape.orchestration.redis import get_redis
from omniscrape.orchestration.targets import endpoint_wanted, new_target, page_kind, relevance, seed_kind
from omniscrape.orchestration.views import bots_out, job_out
from omniscrape.planner.planner import make_plan

log = structlog.get_logger()

MAX_SITES_INSPECTED = 60
INSPECT_AT_ONCE = 6
MAX_PER_TYPE = 4  # crawling bots of one type; more sites than that are shared out among them
RESTRICTED = {
    ErrorClass.CAPTCHA,
    ErrorClass.REFUSED,
    ErrorClass.AUTH_REQUIRED,
    ErrorClass.PAYWALL,
    ErrorClass.ROBOTS_DISALLOWED,
    ErrorClass.SSRF_BLOCKED,
}


TASKS = {
    BotType.DISCOVERY: "Find and read pages on {domain}",
    BotType.BROWSER: "Open pages on {domain} that need JavaScript",
    BotType.API: "Read JSON, XML and feeds from {domain}",
    BotType.DOCUMENT: "Extract text and tables from documents on {domain}",
    BotType.STRUCTURED_DATA: "Read embedded structured data on pages from {domain}",
    BotType.MEDIA: "Collect image, video and audio details from {domain}",
    BotType.VALIDATION: "Check, normalize and deduplicate records",
}


def crew(types: Sequence[str], domains: Sequence[str]) -> list[tuple[BotSpec, str, dict[str, Any], str]]:
    """Decide which bots a job gets: (spec, name, config, assigned domain).

    Network bots that crawl share out the start domains, so slow sites don't hold back fast ones. The first of them also takes any
    domain nobody else is assigned to. There are only a few of them: with one for each of twenty sites, the last ones would still be
    waiting for a free slot when the page limit is used up.
    """
    members: list[tuple[BotSpec, str, dict[str, Any], str]] = []
    for spec in sorted({spec_for(t) for t in types}, key=lambda s: s.order):
        split = spec.type in (BotType.DISCOVERY, BotType.BROWSER) and len(domains) > 1
        if not split:
            members.append((spec, spec.label, {}, domains[0] if len(domains) == 1 else ", ".join(domains)))
            continue
        count = min(len(domains), MAX_PER_TYPE)
        for index in range(count):
            mine = list(domains[index::count])
            config = (
                {"other_domains": [d for d in domains if d not in mine]} if index == 0 else {"domains": mine}
            )
            members.append((spec, f"{spec.label} {index + 1}", config, ", ".join(mine)))
    return members


async def _fail(job: ScrapingJob, error_class: ErrorClass | str, message: str) -> None:
    redis = get_redis()
    async with session_scope() as session:
        row = await session.get_one(ScrapingJob, job.id)
        row.status, row.error_class, row.error, row.finished_at = (
            JobStatus.FAILED,
            str(error_class),
            message,
            utcnow(),
        )
        await log_event(
            session,
            redis,
            owner_id=job.owner_id,
            job_id=job.id,
            event="job.failed",
            level="error",
            message=message,
            error_class=str(error_class),
        )
        await publish(redis, job.owner_id, "job.updated", job.id, await job_out(session, row))


async def prepare(job_id: uuid.UUID) -> None:
    async with session_scope() as session:
        # Compare and swap, so a message delivered twice does the work once.
        job = await session.scalar(
            update(ScrapingJob)
            .where(
                ScrapingJob.id == job_id,
                ScrapingJob.status == JobStatus.QUEUED,
                ScrapingJob.desired_state == DesiredState.RUN,
            )
            .values(status=JobStatus.PREPARING, updated_at=utcnow())
            .returning(ScrapingJob)
        )
    if job is None:
        return
    try:
        await _prepare(job)
    except OmniError as exc:
        await _fail(job, exc.error_class, exc.message)
    except Exception as exc:
        log.exception("preparing the job failed", job_id=str(job_id))
        await _fail(job, ErrorClass.INTERNAL, f"The job could not be prepared: {type(exc).__name__}: {exc}")


async def _load_auth(job: ScrapingJob, config: JobConfig) -> AuthSpec | None:
    if not config.credential_id:
        return None
    from omniscrape.security.crypto import decrypt

    async with session_scope() as session:
        row = await session.scalar(
            select(Credential).where(
                Credential.id == uuid.UUID(config.credential_id), Credential.owner_id == job.owner_id
            )
        )
        return (
            AuthSpec(row.domain, row.scheme, decrypt(row.secret_encrypted), row.header_name) if row else None
        )  # type: ignore[arg-type]


async def _prepare(job: ScrapingJob) -> None:
    config = JobConfig.model_validate(job.config)
    settings, redis = get_settings().for_identity(config.identity), get_redis()

    async def say(event: str, message: str, level: str = "info", **context: Any) -> None:
        async with session_scope() as session:
            await log_event(
                session,
                redis,
                owner_id=job.owner_id,
                job_id=job.id,
                event=event,
                message=message,
                level=level,
                **context,
            )

    async with session_scope() as session:
        await publish(
            redis,
            job.owner_id,
            "job.updated",
            job.id,
            await job_out(session, await session.get_one(ScrapingJob, job.id)),
        )
    scope = UrlScope(
        config.start_urls, config.allowed_domains, config.include_patterns, config.exclude_patterns
    )
    starts = list(dict.fromkeys(u for u in map(normalize_url, config.start_urls) if u))
    if not starts:
        raise OmniError("None of the start addresses is a valid web address", ErrorClass.CLIENT_ERROR)

    # 1. Look at one page per start domain.
    first_by_domain: dict[str, str] = {}
    for url in starts:
        first_by_domain.setdefault(registrable_domain(url), url)
    profiles: dict[str, SiteProfile] = {}
    sample = None
    sitemap_targets: list[tuple[str, str]] = []
    async with SafeFetcher(
        settings,
        redis=redis,
        scope=scope.in_domain,
        auth=await _load_auth(job, config),
        crawl_delay=config.crawl_delay_seconds,
        max_concurrency=config.max_concurrency,
        timeout=config.page_timeout_seconds,
    ) as fetcher:
        # Side by side, because one site that never answers would hold up all the others. The order stays the one of the request.
        gate = asyncio.Semaphore(INSPECT_AT_ONCE)
        sites = list(first_by_domain.items())[:MAX_SITES_INSPECTED]
        per_site = min(20_000, max(100, config.max_pages * 5 // len(sites)))

        async def look(domain: str, url: str) -> tuple[SiteProfile, Any, list[tuple[str, str]]]:
            async with gate:
                await say("site.inspecting", f"Looking at {url}")
                profile, page = await inspect_site(url, fetcher)
                traits = [
                    name.replace("_", " ") for name, signal in profile.traits.items() if signal.detected
                ]
                if profile.failure:
                    await say(
                        "site.failed",
                        f"{domain}: {profile.failure['reason']}",
                        "warning",
                        url=url,
                        error_class=profile.failure["error_class"],
                        suggestion=profile.failure["suggestion"],
                    )
                    return profile, page, []
                await say(
                    "site.profiled",
                    f"{domain}: {', '.join(traits) or 'no special traits'}",
                    strategy=profile.strategy,
                )
                asked_for_data = (
                    seed_kind(url, _content_type(profile), config, frozenset(TargetKind)) == TargetKind.API
                )  # a feed or an endpoint was named, not the whole site
                if not config.use_sitemap or not config.follow_links or asked_for_data:
                    return profile, page, []
                rules = await fetcher.robots_for(url)
                found, entries = await discover_sitemaps(url, fetcher, rules, limit=per_site)
                profile.sitemap_urls = found
                if found:
                    await say(
                        "site.sitemap",
                        f"{domain}: the sitemap lists {len(entries)} pages",
                        sitemaps=found[:5],
                    )
                return profile, page, [(entry.url, domain) for entry in entries]

        looks = await asyncio.gather(*(look(domain, url) for domain, url in sites))
        for (domain, _), (profile, page, listed) in zip(sites, looks, strict=True):
            profiles[domain] = profile
            sample = sample or page
            sitemap_targets += listed
    async with session_scope() as session:
        for domain, profile in profiles.items():
            session.add(
                WebsiteProfile(
                    owner_id=job.owner_id,
                    job_id=job.id,
                    domain=domain,
                    start_url=profile.url,
                    profile=profile.model_dump(mode="json"),
                )
            )
    failures = [p.failure for p in profiles.values() if p.failure]
    if len(failures) == len(profiles) and all(
        f["error_class"] in RESTRICTED
        or f["error_class"] in (ErrorClass.DNS, ErrorClass.NOT_FOUND, ErrorClass.TLS)
        for f in failures
    ):
        raise OmniError(failures[0]["reason"], ErrorClass(failures[0]["error_class"]))

    # 2. Plan.
    main = next((p for p in profiles.values() if not p.failure), next(iter(profiles.values())))
    llm = get_provider(settings)
    try:
        plan: ExtractionPlan = await make_plan(
            job.instruction, config, _together(main, profiles.values()), sample, llm
        )
    finally:
        if llm:
            await llm.aclose()
    await say("job.planned", plan.summary or "The plan is ready", planner=plan.planner, steps=plan.steps)
    if not config.bot_types:
        plan.bot_types = _with_bots_for(starts, plan.bot_types)
    for warning in plan.warnings:
        await say("job.warning", warning, "warning")

    # 3. Create the crew and seed the frontier in one transaction.
    types = [str(t) for t in plan.bot_types] or [BotType.DISCOVERY, BotType.VALIDATION]
    members = crew(types, list(first_by_domain))
    kinds = frozenset(kind for spec, *_ in members for kind in spec.consumes)
    targets = [
        new_target(
            seed_kind(url, _content_type(profiles.get(registrable_domain(url))), config, kinds),
            url,
            priority=100,
        )
        for url in starts
    ]
    for url, _domain in sitemap_targets:
        normalized = normalize_url(url)
        if normalized and scope.allows(normalized):
            kind = (
                TargetKind.DOCUMENT
                if TargetKind.DOCUMENT in kinds and is_document_url(normalized)
                else page_kind(config, kinds)
            )
            targets.append(
                new_target(kind, normalized, depth=1, priority=relevance(normalized, "", plan.url_hints) - 1)
            )
    for profile in profiles.values():
        if TargetKind.API in kinds:
            targets += [
                new_target(TargetKind.API, u, depth=1, priority=20)
                for u in map(normalize_url, profile.api_endpoints)
                if u and endpoint_wanted(u, config, plan, scope)
            ]
    workable = [t for t in targets if t.kind in kinds and t.depth <= config.max_depth]
    if not workable:
        raise OmniError(
            "None of the selected bots can start from this address. Add the Discovery bot.",
            ErrorClass.UNSUPPORTED_CONTENT,
        )
    async with session_scope() as session:
        row = await session.scalar(select(ScrapingJob).where(ScrapingJob.id == job.id).with_for_update())
        assert row is not None
        row.plan = plan.model_dump(mode="json")
        if row.desired_state == DesiredState.STOP:
            row.status, row.finished_at = JobStatus.STOPPED, utcnow()
            return
        row.status, row.started_at = JobStatus.RUNNING, utcnow()
        added = await add_targets(session, job.id, workable)
        bots = []
        for spec, name, bot_config, domain in members:
            bot = Bot(
                id=uuid.uuid4(),
                job_id=job.id,
                bot_type=spec.type,
                name=name,
                config=bot_config,
                assigned_domain=domain[:255],
                desired_state=row.desired_state,
            )
            session.add(bot)
            session.add(
                BotAssignment(
                    bot_id=bot.id,
                    job_id=job.id,
                    domain=domain[:255],
                    task=TASKS.get(spec.type, "{domain}").format(domain=domain),
                    target_kinds=list(spec.consumes),
                )
            )  # type: ignore[call-overload]
            bots.append(bot)
        await session.flush()
    for bot in bots:
        enqueue_bot(bot.id, job.priority)
    await say(
        "job.started",
        f"{len(bots)} bots are starting with {added} {'address' if added == 1 else 'addresses'}",
    )
    async with session_scope() as session:
        await publish(
            redis,
            job.owner_id,
            "job.updated",
            job.id,
            await job_out(session, await session.get_one(ScrapingJob, job.id)),
        )
        for view in await bots_out(session, bots):
            await publish(redis, job.owner_id, "bot.updated", job.id, view)


_DATA_ADDRESS = re.compile(
    r"\.(?:json|xml|rss|atom|cms)(?:$|\?)|[?&](?:format|output|file_type)=(?:rss|json|xml|atom)\b|(?:^|[/._-])(?:rss|feeds?|atom|api)(?:[/._-]|\d|$)",
    re.I,
)


def _with_bots_for(starts: Sequence[str], types: Sequence[BotType]) -> list[BotType]:
    """A start address that is a file or a feed needs the bot that reads it, also when another address set the plan."""
    wanted = set(types)
    if any(is_document_url(url) for url in starts):
        wanted.add(BotType.DOCUMENT)
    if any(_DATA_ADDRESS.search(url.split("://", 1)[-1]) for url in starts):
        wanted.add(BotType.API)
    return [bot for bot in BotType if bot in wanted]


def _together(main: SiteProfile, profiles: Iterable[SiteProfile]) -> SiteProfile:
    """What the sites of a job need, seen as one. A job for a shop and a feed needs the bots for both."""
    others = [p for p in profiles if p is not main and not p.failure]
    if not others:
        return main
    traits = dict(main.traits)
    for profile in others:
        for name, signal in profile.traits.items():
            known = traits.get(name)
            if signal.detected and (
                known is None or not known.detected or known.confidence < signal.confidence
            ):
                traits[name] = signal
    return main.model_copy(
        update={
            "traits": traits,
            "render_required": any(p.render_required for p in (main, *others)),
            "api_endpoints": list(dict.fromkeys(u for p in (main, *others) for u in p.api_endpoints)),
        }
    )


def _content_type(profile: SiteProfile | None) -> str:
    """The engine lists the start URL itself under api_endpoints when it answered with data instead of a page."""
    return (
        "json"
        if profile and (profile.final_url in profile.api_endpoints or profile.url in profile.api_endpoints)
        else ""
    )
