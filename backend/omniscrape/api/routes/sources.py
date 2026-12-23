"""The source catalog, and a check of what an address answers today."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omniscrape.api.deps import CurrentUser, SessionDep, invalid
from omniscrape.config import get_settings
from omniscrape.contracts import AuthSpec, JobConfig, SiteProfile
from omniscrape.db.models import Credential, WebsiteProfile
from omniscrape.enums import ErrorClass
from omniscrape.errors import OmniError, advice_for
from omniscrape.orchestration.redis import get_redis
from omniscrape.security.crypto import decrypt
from omniscrape.sources.catalog import REVIEWED, SOURCES, source_for
from omniscrape.sources.live import LiveRead, preset_at, read_live
from omniscrape.sources.models import Preset, Source

router = APIRouter(prefix="/sources", tags=["sources"])

CHECK_SECONDS = 25.0
REMEMBERED = 1_000
_slots = asyncio.Semaphore(6)

Verdict = Literal[
    "open",
    "needs_browser",
    "robots",
    "bot_check",
    "sign_in",
    "paywall",
    "refused",
    "rate_limited",
    "not_found",
    "unreachable",
    "failed",
]
_VERDICTS: dict[str, Verdict] = {
    ErrorClass.ROBOTS_DISALLOWED: "robots",
    ErrorClass.CAPTCHA: "bot_check",
    ErrorClass.AUTH_REQUIRED: "sign_in",
    ErrorClass.PAYWALL: "paywall",
    ErrorClass.CLIENT_ERROR: "refused",
    ErrorClass.REFUSED: "refused",
    ErrorClass.RATE_LIMITED: "rate_limited",
    ErrorClass.NOT_FOUND: "not_found",
    ErrorClass.DNS: "unreachable",
    ErrorClass.CONNECTION: "unreachable",
    ErrorClass.TLS: "unreachable",
    ErrorClass.TIMEOUT: "unreachable",
    ErrorClass.SERVER_ERROR: "unreachable",
}


class SourceCheck(BaseModel):
    url: str
    source_id: str | None = Field(None, description="Catalog entry this address belongs to")
    verdict: Verdict
    reason: str
    suggestion: str = ""
    status_code: int | None = None
    title: str | None = None
    traits: list[str] = Field(default_factory=list)
    crawl_delay: float | None = None
    records: int | None = Field(None, description="Records on the first page, for addresses of a preset")
    more: bool = Field(False, description="There are further pages")
    sample: dict[str, Any] = Field(default_factory=dict, description="The first record that came back")
    checked_at: datetime


class SourceOut(Source):
    last_check: SourceCheck | None = None


class SourceList(BaseModel):
    reviewed: str = Field(description="When a person last went through the catalog")
    items: list[SourceOut]


class CheckIn(BaseModel):
    url: str = Field(max_length=2048)
    identity: str = Field("", max_length=200)


def _judge(row: WebsiteProfile) -> SourceCheck:
    profile = SiteProfile.model_validate(row.profile)
    source = source_for(row.start_url)
    traits = [name for name, signal in profile.traits.items() if signal.detected]
    live = row.profile.get("live") or {}
    if profile.failure:
        verdict = _VERDICTS.get(profile.failure["error_class"], "failed")
        reason, suggestion = profile.failure["reason"], profile.failure["suggestion"]
    elif profile.render_required:
        verdict, reason, suggestion = (
            "needs_browser",
            "Readable, but the page builds its content with JavaScript",
            "The Browser bot is added automatically.",
        )
    elif live:
        verdict, reason, suggestion = "open", "The data was read", ""
    else:
        verdict, reason, suggestion = "open", "Readable without a browser", ""
    if source and source.access == "licensed" and verdict in ("open", "needs_browser"):
        suggestion = "It answers, but its terms rule out automated collection. Use the official route."
    return SourceCheck(
        url=row.start_url,
        source_id=source.id if source else None,
        verdict=verdict,
        reason=reason,
        suggestion=suggestion,
        status_code=profile.status_code,
        title=profile.title,
        traits=traits,
        crawl_delay=profile.robots.get("crawl_delay"),
        records=live.get("records"),
        more=live.get("more", False),
        sample=live.get("sample") or {},
        checked_at=row.created_at,
    )


@router.get("")
async def list_sources(user: CurrentUser, session: SessionDep) -> SourceList:
    rows = await session.scalars(
        select(WebsiteProfile)
        .where(WebsiteProfile.owner_id == user.id, WebsiteProfile.job_id.is_(None))
        .order_by(WebsiteProfile.created_at.desc())
        .limit(REMEMBERED)
    )
    latest: dict[str, SourceCheck] = {}
    for row in rows:
        check = _judge(row)
        if check.source_id:
            latest.setdefault(check.source_id, check)
    items = [
        SourceOut(**source.model_dump(), last_check=latest.get(source.id)) for source in SOURCES.values()
    ]
    return SourceList(reviewed=REVIEWED, items=items)


@router.post("/check")
async def check_source(payload: CheckIn, user: CurrentUser, session: SessionDep) -> SourceCheck:
    """Read robots.txt and one page, and say what stands in the way, if anything. Clients call this once per address.

    For the start address of a preset, the data itself is read and the records in it are counted.
    """
    from omniscrape.detection.engine import inspect_site
    from omniscrape.net.fetcher import SafeFetcher
    from omniscrape.net.urls import host_of, normalize_url

    try:
        config = JobConfig.model_validate({"start_urls": [payload.url], "identity": payload.identity})
    except ValidationError as exc:
        problem = exc.errors()[0]
        raise invalid(
            problem["msg"].removeprefix("Value error, "),
            "body",
            "identity" if "identity" in problem["loc"] else "url",
        ) from None
    url = normalize_url(config.start_urls[0]) or config.start_urls[0]
    settings = get_settings().for_identity(config.identity)
    known, live = preset_at(url), None
    auth = await _saved_key(session, user.id, known[1]) if known else None
    await session.commit()  # don't hold a connection while the site answers
    async with _slots:
        try:
            async with (
                asyncio.timeout(CHECK_SECONDS),
                SafeFetcher(settings, redis=get_redis(), auth=auth) as fetcher,
            ):
                if known:
                    live = await read_live(url, fetcher, known[1])
                    profile = _readable(url, live)
                else:
                    profile, _ = await inspect_site(url, fetcher)
        except TimeoutError:
            profile = _unreadable(url, ErrorClass.TIMEOUT, f"No answer within {CHECK_SECONDS:.0f} seconds")
        except OmniError as exc:
            profile = _unreadable(url, exc.error_class, exc.message)
    row = WebsiteProfile(
        id=uuid.uuid4(),
        owner_id=user.id,
        job_id=None,
        domain=host_of(url)[:255],
        start_url=url,
        profile=profile.model_dump(mode="json") | ({"live": live.model_dump(mode="json")} if live else {}),
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return _judge(row)


async def _saved_key(session: AsyncSession, owner_id: uuid.UUID, preset: Preset) -> AuthSpec | None:
    """The person's own key for an API that needs one, newest first."""
    need = next((need for need in preset.needs if need.kind == "credential"), None)
    if need is None:
        return None
    row = await session.scalar(
        select(Credential)
        .where(
            Credential.owner_id == owner_id,
            Credential.domain == need.domain,
            Credential.scheme == need.scheme,
        )
        .order_by(Credential.created_at.desc())
        .limit(1)
    )
    return AuthSpec(row.domain, row.scheme, decrypt(row.secret_encrypted), row.header_name) if row else None  # type: ignore[arg-type]


def _readable(url: str, live: LiveRead) -> SiteProfile:
    from omniscrape.net.urls import host_of

    return SiteProfile(url=url, final_url=url, domain=host_of(url), status_code=live.status_code)


def _unreadable(url: str, error_class: ErrorClass, reason: str) -> SiteProfile:
    from omniscrape.net.urls import host_of

    return SiteProfile(
        url=url,
        final_url=url,
        domain=host_of(url),
        failure={"error_class": str(error_class), "reason": reason, "suggestion": advice_for(error_class)},
    )
