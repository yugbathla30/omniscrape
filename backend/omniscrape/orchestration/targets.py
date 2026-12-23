"""Small rules about targets that planning and several bots share: how to build one, which kind it is, how urgent."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from omniscrape.contracts import ExtractionPlan, JobConfig
from omniscrape.enums import RenderMode, TargetKind
from omniscrape.extraction.documents import is_document_url
from omniscrape.net.urls import UrlScope, registrable_domain, url_hash
from omniscrape.orchestration.frontier import NewTarget


def new_target(
    kind: str,
    url: str,
    *,
    depth: int = 0,
    priority: int = 0,
    page_id: uuid.UUID | None = None,
    metered: bool = True,
    meta: dict[str, Any] | None = None,
) -> NewTarget:
    return NewTarget(
        kind=kind,
        url=url,
        url_hash=url_hash(url),
        domain=registrable_domain(url),
        depth=depth,
        priority=priority,
        page_id=page_id,
        metered=metered,
        meta=meta or {},
    )


def relevance(url: str, text: str, hints: Sequence[str]) -> int:
    """How well a link matches what the user asked for. Higher is fetched earlier."""
    haystack = f"{url} {text}".lower()
    return min(30, 10 * sum(1 for hint in hints if hint and hint.lower() in haystack))


def page_kind(config: JobConfig, kinds: frozenset[str]) -> str:
    """Pages go straight to the browser when the user insists on rendering, or when nothing else can read them."""
    if TargetKind.RENDER in kinds and (config.render == RenderMode.ALWAYS or TargetKind.PAGE not in kinds):
        return TargetKind.RENDER
    return TargetKind.PAGE


def seed_kind(url: str, content_type: str, config: JobConfig, kinds: frozenset[str]) -> str:
    if TargetKind.DOCUMENT in kinds and is_document_url(url):
        return TargetKind.DOCUMENT
    if TargetKind.API in kinds and (
        "json" in content_type or ("xml" in content_type and "html" not in content_type)
    ):
        return TargetKind.API
    return page_kind(config, kinds)


def endpoint_wanted(url: str, config: JobConfig, plan: ExtractionPlan, scope: UrlScope) -> bool:
    """Should the job read a data address that the site advertises, such as a feed or a catalogue?

    Sites link the same feeds from every page. When someone asked for particular fields, a feed about something else would only add
    noise, so its address has to fit the request. Calls that a page makes for its own content don't go through here.
    """
    if not scope.allows(url):
        return False
    return "api" in plan.data_types or not plan.url_hints or relevance(url, "", plan.url_hints) > 0
