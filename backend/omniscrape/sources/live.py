"""Reads one address of the catalog for real and counts what is in it, with the same code that a crawl uses."""

from __future__ import annotations

import asyncio
from typing import Any

from pydantic import BaseModel, Field

from omniscrape.config import get_settings
from omniscrape.contracts import FetchResult, JobConfig, RecordDraft
from omniscrape.enums import ErrorClass
from omniscrape.errors import ExtractionError
from omniscrape.net.fetcher import SafeFetcher
from omniscrape.net.urls import normalize_url
from omniscrape.sources.catalog import SOURCES
from omniscrape.sources.models import Preset, Source

_LONG = ("text", "content", "summary", "description")


class LiveRead(BaseModel):
    records: int = Field(description="On the first page of data")
    more: bool = Field(False, description="The source has further pages, which a crawl reads too")
    sample: dict[str, Any] = Field(default_factory=dict, description="The first record")
    elapsed_ms: int = 0
    status_code: int = 200


def preset_at(url: str) -> tuple[Source, Preset] | None:
    """The preset that starts at this address."""
    wanted = normalize_url(url)
    for source in SOURCES.values():
        for preset in source.presets:
            if wanted in (normalize_url(start) for start in preset.config.get("start_urls", [])):
                return source, preset
    return None


async def read_live(url: str, fetcher: SafeFetcher, preset: Preset) -> LiveRead:
    """Raises OmniError when the address can't be read, or when there is no data in what came back."""
    result = await fetcher.fetch(url, accept="*/*", max_bytes=get_settings().max_document_bytes)
    drafts, more = await asyncio.to_thread(_records, result, JobConfig.model_validate(preset.config))
    if not drafts:
        raise ExtractionError(
            "It answered, but there were no records in the answer", ErrorClass.NO_DATA, url=url
        )
    return LiveRead(
        records=len(drafts),
        more=more,
        sample=_short(drafts[0].data),
        elapsed_ms=round(result.elapsed_ms),
        status_code=result.status_code,
    )


def _records(result: FetchResult, config: JobConfig) -> tuple[list[RecordDraft], bool]:
    from omniscrape.extraction.apis import parse_api
    from omniscrape.extraction.documents import extract_document

    if "document" in config.bot_types:
        drafts = extract_document(
            result.final_url, result.content_type, result.body, config.extraction_schema
        )
        return [draft for draft in drafts if draft.record_type != "document"], False
    payload = parse_api(
        result.final_url, result.content_type, result.body, config.extraction_schema, result.headers
    )
    return payload.records, bool(payload.next_urls)


def _short(data: dict[str, Any]) -> dict[str, Any]:
    """Enough of a record to recognize it."""
    shown = {}
    for name, value in data.items():
        if value in (None, "", [], {}) or name.startswith("_") or isinstance(value, (dict, list)):
            continue
        if isinstance(value, str) and len(value) > 160:
            value = f"{value[:157].rstrip()}..."
        shown[name] = value
        if len(shown) == 12:
            break
    return shown
