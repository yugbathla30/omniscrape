from __future__ import annotations

import asyncio

import structlog
from fastapi import APIRouter
from pydantic import ValidationError

from omniscrape.api.deps import CurrentUser, SessionDep, invalid
from omniscrape.config import get_settings
from omniscrape.contracts import JobConfig, SiteProfile
from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError, OmniError, advice_for
from omniscrape.orchestration.redis import get_redis
from omniscrape.orchestration.service import clamp_config
from omniscrape.planner.limits import settings_in
from omniscrape.schemas import InspectIn, InspectOut

router = APIRouter(tags=["inspect"])
log = structlog.get_logger()

READ_SECONDS = 25.0
_slots = asyncio.Semaphore(4)  # reading and planning is work for this process, so only a few run at once


def _unreadable(url: str, error: OmniError) -> SiteProfile:
    from omniscrape.net.urls import host_of

    failure = {
        "error_class": str(error.error_class),
        "reason": error.message,
        "suggestion": advice_for(error.error_class),
    }
    return SiteProfile(
        url=url, final_url=url, domain=host_of(url), status_code=error.status_code, failure=failure
    )


@router.post("/inspect")
async def inspect(payload: InspectIn, user: CurrentUser, session: SessionDep) -> InspectOut:
    """Read a site and propose a plan. A site that can't be read is an answer too: `profile.failure` says why."""
    from omniscrape.detection.engine import inspect_site
    from omniscrape.llm.base import get_provider
    from omniscrape.net.fetcher import SafeFetcher
    from omniscrape.planner.planner import make_plan

    await session.commit()  # give the connection back; the rest takes seconds and doesn't need it
    named = settings_in(payload.instruction)
    try:
        config = clamp_config(
            JobConfig.model_validate(
                {"start_urls": [payload.url], "render": payload.render, "identity": payload.identity, **named}
            )
        )
    except ValidationError as exc:
        problem = exc.errors()[0]
        field = "identity" if "identity" in problem["loc"] else "url"
        raise invalid(problem["msg"].removeprefix("Value error, "), "body", field) from None
    settings = get_settings().for_identity(config.identity)
    url, sample = config.start_urls[0], None
    async with _slots:
        try:
            async with asyncio.timeout(READ_SECONDS), SafeFetcher(settings, redis=get_redis()) as fetcher:
                profile, sample = await inspect_site(url, fetcher)
        except TimeoutError:
            profile = _unreadable(
                url,
                FetchError(
                    f"The site took longer than {READ_SECONDS:.0f} seconds to read.", ErrorClass.TIMEOUT
                ),
            )
        except OmniError as exc:
            profile = _unreadable(url, exc)
        model = get_provider(settings)
        try:
            plan = await make_plan(payload.instruction, config, profile, sample, model)
        finally:
            if model is not None:
                await model.aclose()
    for name in ("max_pages", "max_depth", "output_format"):
        if name in named:
            setattr(plan, name, getattr(config, name))
    log.info(
        "site inspected",
        user_id=str(user.id),
        domain=profile.domain,
        failure=(profile.failure or {}).get("error_class"),
    )
    return InspectOut(profile=profile, plan=plan)
