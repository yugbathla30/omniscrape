from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY, array
from sqlalchemy.types import String

from omniscrape.bots.base import Bot
from omniscrape.bots.registry import register
from omniscrape.contracts import SchemaSpec
from omniscrape.db.models import CrawlTarget, ExtractedRecord
from omniscrape.db.session import session_scope
from omniscrape.enums import RecordStatus
from omniscrape.extraction.validate import (
    conflicts,
    dedupe_keys,
    fingerprint,
    is_page_of,
    merge,
    normalize_record,
    separate_rows,
)

BATCH = 200


@dataclass(slots=True)
class Checked:
    """A raw record after normalization, before it is compared with the others."""

    row: ExtractedRecord
    data: dict[str, Any]
    issues: list[dict[str, Any]] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)


@register(
    type="validation",
    label="Validation",
    description="Normalizes values, reports missing or odd ones, and merges records that describe the same thing",
    order=90,
)
class ValidationBot(Bot):
    async def handle(self, target: CrawlTarget) -> None:
        raise NotImplementedError("The Validation bot works on records, not on targets")

    async def run(self) -> None:
        ctx = self.ctx
        while not ctx.control.requested:
            if await self.check_batch():
                self._idle_since = None
            elif await self.idle(ctx.config.max_concurrency):
                return

    def _schema_for(self, record_type: str) -> SchemaSpec | None:
        schema = self.ctx.schema
        return schema if schema and record_type == schema.entity else None

    def _check(self, rows: Sequence[ExtractedRecord]) -> list[Checked]:
        checked = []
        for row in rows:
            schema = self._schema_for(row.record_type)
            data, issues = normalize_record(row.data, schema)
            checked.append(
                Checked(
                    row,
                    data,
                    issues,
                    dedupe_keys(row.record_type, data, schema, row.source_url, row.is_detail)[:20],
                )
            )
        return checked

    async def check_batch(self) -> bool:
        """Validate one batch in one transaction. Returns False when there was nothing to do."""
        ctx = self.ctx
        async with session_scope() as session:
            rows = list(
                await session.scalars(
                    select(ExtractedRecord)
                    .where(ExtractedRecord.job_id == ctx.job_id, ExtractedRecord.status == RecordStatus.RAW)
                    .order_by(ExtractedRecord.created_at, ExtractedRecord.id)
                    .limit(BATCH)
                    .with_for_update(skip_locked=True)
                )
            )
            if not rows:
                return False
            ctx.current_task = f"Checking {len(rows)} records"
            checked = await asyncio.to_thread(self._check, rows)
            keys = sorted({key for item in checked for key in item.keys})
            known: list[ExtractedRecord] = []
            if keys:
                known = list(
                    await session.scalars(
                        select(ExtractedRecord)
                        .where(
                            ExtractedRecord.job_id == ctx.job_id,
                            ExtractedRecord.status.in_((RecordStatus.VALID, RecordStatus.INVALID)),
                            ExtractedRecord.dedupe_keys.op("&&")(
                                array(keys, type_=ARRAY(String(80)).item_type)
                            ),
                        )
                        .order_by(ExtractedRecord.created_at)
                    )
                )
            index: dict[tuple[str, str], list[ExtractedRecord]] = {}
            for row in known:
                self._remember(index, row)
            valid = duplicates = invalid = 0
            for item in checked:
                primary = self._find_primary(index, item)
                if primary is not None:
                    self._absorb(primary, item)
                    self._remember(index, primary)
                    duplicates += 1
                    continue
                self._accept(item.row, item.data, item.issues, item.keys)
                self._remember(index, item.row)
                valid += item.row.status == RecordStatus.VALID
                invalid += item.row.status == RecordStatus.INVALID
        ctx.counters.records += len(rows)
        parts = [
            f"{valid} valid",
            f"{duplicates} merged as duplicates" if duplicates else "",
            f"{invalid} incomplete" if invalid else "",
        ]
        ctx.log(
            "info",
            "records.checked",
            f"Checked {len(rows)} record{'' if len(rows) == 1 else 's'}: {', '.join(p for p in parts if p)}",
            valid=valid,
            duplicates=duplicates,
            invalid=invalid,
        )
        return True

    @staticmethod
    def _remember(index: dict[tuple[str, str], list[ExtractedRecord]], row: ExtractedRecord) -> None:
        for key in row.dedupe_keys:
            bucket = index.setdefault((row.record_type, key), [])
            if row not in bucket:
                bucket.append(row)

    def _find_primary(
        self, index: dict[tuple[str, str], list[ExtractedRecord]], item: Checked
    ) -> ExtractedRecord | None:
        schema = self._schema_for(item.row.record_type)
        for key in item.keys:
            for row in index.get((item.row.record_type, key), ()):
                if row.id == item.row.id or separate_rows(
                    key, row.method, item.row.method, row.source_url, item.row.source_url
                ):
                    continue
                if row.is_detail != item.row.is_detail:
                    page, entry = (row, item.data) if row.is_detail else (item.row, row.data)
                    if is_page_of(page.source_url, entry, schema):
                        return row
                if not conflicts(row.data, item.data, schema):
                    return row
        return None

    def _absorb(self, primary: ExtractedRecord, item: Checked) -> None:
        """Fill the gaps of the record we keep, then mark the other one as its duplicate."""
        # What a page says about its own subject counts for more than the teaser that led to it.
        page_wins = item.row.is_detail and not primary.is_detail
        merged = merge(item.data, primary.data) if page_wins else merge(primary.data, item.data)
        if page_wins:
            primary.is_detail, primary.source_url = True, item.row.source_url
            primary.page_id, primary.method = item.row.page_id, item.row.method
        keys = list(dict.fromkeys([*primary.dedupe_keys, *item.keys]))[:40]
        if merged != primary.data:
            data, issues = normalize_record(merged, self._schema_for(primary.record_type))
            primary.confidence = max(primary.confidence, item.row.confidence)
            self._accept(primary, data, issues, keys)
        elif keys != primary.dedupe_keys:
            primary.dedupe_keys = keys
        row = item.row
        if item.data != row.data:
            row.raw_data, row.data = row.data, item.data
        row.issues, row.dedupe_keys = item.issues, item.keys
        row.status, row.duplicate_of = RecordStatus.DUPLICATE, primary.id

    @staticmethod
    def _accept(
        row: ExtractedRecord, data: dict[str, Any], issues: list[dict[str, Any]], keys: list[str]
    ) -> None:
        if data != row.data:
            row.raw_data = row.raw_data or row.data
            row.data = data
        row.issues, row.dedupe_keys = issues, keys
        row.fingerprint = fingerprint(row.record_type, data)
        row.status = (
            RecordStatus.INVALID
            if any(issue.get("code") == "missing_required" for issue in issues)
            else RecordStatus.VALID
        )
