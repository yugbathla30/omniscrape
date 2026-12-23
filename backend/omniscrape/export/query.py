"""Which records match, and in what order. Used by GET /records and by exports, so both always agree.

Field names and values come from people, so they only ever travel as bind parameters.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Numeric,
    Text,
    and_,
    any_,
    case,
    cast,
    exists,
    func,
    literal,
    literal_column,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID

from omniscrape.contracts import SchemaSpec
from omniscrape.db.models import ExtractedRecord, ScrapingJob
from omniscrape.schemas import FieldFilter

# Long enough for any real number, short enough to never overflow a numeric.
NUMBER_PATTERN = r"^\s*[+-]?[0-9]{1,40}(\.[0-9]{1,40})?\s*$"
_NUMBER = re.compile(NUMBER_PATTERN)
# Names that mean a column of the record rather than a key in its data.
_COLUMNS: dict[str, Any] = {
    "created_at": ExtractedRecord.created_at,
    "confidence": ExtractedRecord.confidence,
    "source_url": ExtractedRecord.source_url,
}

Clause = ColumnElement[bool]


@dataclass(slots=True)
class RecordFilter:
    """Everything that can narrow down records. Empty collections, "" and None mean "any"."""

    job_id: uuid.UUID | None = None
    owner_id: uuid.UUID | None = None  # needed when there is no job_id
    record_ids: Collection[uuid.UUID] = ()
    record_types: Collection[str] = ()
    statuses: Collection[str] = ()
    bot_ids: Collection[uuid.UUID] = ()
    method: str | None = None
    search: str = ""
    filters: Sequence[FieldFilter] = ()


def conditions(chosen: RecordFilter) -> list[Clause]:
    """WHERE clauses for a filter. Raises ValueError with a readable message when a filter makes no sense."""
    record = ExtractedRecord
    if chosen.job_id is not None:
        clauses: list[Clause] = [record.job_id == chosen.job_id]
    elif chosen.owner_id is not None:
        clauses = [record.job_id.in_(select(ScrapingJob.id).where(ScrapingJob.owner_id == chosen.owner_id))]
    else:
        raise ValueError("Choose a job.")
    if chosen.record_ids:
        clauses.append(one_of(record.id, chosen.record_ids))
    if chosen.record_types:
        clauses.append(one_of(record.record_type, chosen.record_types))
    if chosen.statuses:
        clauses.append(record.status.in_([str(status) for status in chosen.statuses]))
    if chosen.bot_ids:
        clauses.append(one_of(record.bot_id, chosen.bot_ids))
    if chosen.method:
        clauses.append(record.method == chosen.method)
    if term := chosen.search.strip():
        clauses.append(_search(term))
    clauses.extend(_field_filter(item) for item in chosen.filters)
    return clauses


def one_of(column: Any, values: Collection[Any]) -> Clause:
    """Like IN, but with one array parameter. PostgreSQL takes no more than 65,535 parameters."""
    kind = UUID(as_uuid=True) if isinstance(next(iter(values)), uuid.UUID) else Text()
    return column == any_(literal(list(values), ARRAY(kind)))


def sort_keys(sort: str) -> list[ColumnElement[Any]]:
    """What to sort by, with NULLS LAST in both directions: numbers by value, then text ignoring case, then empty ones."""
    if sort in _COLUMNS:
        return [_COLUMNS[sort]]
    value = _Value(sort)
    return [
        value.number,
        case(
            (or_(value.empty, value.number.is_not(None)), None), else_=func.left(func.lower(value.text), 200)
        ),
    ]


def job_schema(job: ScrapingJob) -> SchemaSpec | None:
    """The fields the job was asked for: the plan's when it has one, else the ones the person configured."""
    for source in (job.plan, job.config):
        if source and source.get("extraction_schema"):
            return SchemaSpec.model_validate(source["extraction_schema"])
    return None


class _Value:
    """One key of a record's data, seen as JSON, as text and as a number."""

    def __init__(self, key: str):
        self.json = ExtractedRecord.data[key]
        self.text = ExtractedRecord.data[key].astext
        self.kind = func.jsonb_typeof(self.json)
        self.empty = func.coalesce(self.json, literal_column("'null'::jsonb")).in_(
            [literal_column(f"'{empty}'::jsonb") for empty in ("null", '""', "[]", "{}")]
        )
        # CASE guarantees that the cast only runs on text that is a number.
        self.number = case(
            (
                or_(
                    self.kind == "number", and_(self.kind == "string", self.text.regexp_match(NUMBER_PATTERN))
                ),
                cast(self.text, Numeric),
            )
        )


def _search(term: str) -> Clause:
    """Find a term in any value, at any depth, or in the source URL. Keys don't count."""
    nodes = func.jsonb_path_query(
        ExtractedRecord.data, literal_column("'strict $.**'::jsonpath"), type_=JSONB
    ).column_valued("node")
    text = nodes.op("#>>", return_type=Text())(literal_column("'{}'::text[]"))
    in_values = exists(
        select(literal_column("1")).where(
            func.jsonb_typeof(nodes).in_(("string", "number", "boolean")),
            text.icontains(term, autoescape=True),
        )
    )
    # A look at the whole document as text rules most records out cheaply. It needs the term escaped the way JSON is.
    escaped = json.dumps(term, ensure_ascii=False)[1:-1]
    plausible = cast(ExtractedRecord.data, Text).icontains(escaped, autoescape=True)
    return or_(ExtractedRecord.source_url.icontains(term, autoescape=True), and_(plausible, in_values))


def _field_filter(item: FieldFilter) -> Clause:
    if item.field in _COLUMNS:
        return _column_filter(item)
    value, wanted = _Value(item.field), item.value.strip()
    match item.op:
        case "empty":
            return value.empty
        case "not_empty":
            return ~value.empty
        case "contains":
            return value.text.icontains(wanted, autoescape=True)
        case "equals":
            return _equals(value, wanted)
        case "not_equals":
            return ~func.coalesce(_equals(value, wanted), literal_column("false"))
    if not wanted:
        raise ValueError(f"Enter a value to compare {item.field!r} with.")
    if _NUMBER.match(wanted):
        left, right = value.number, literal(Decimal(wanted), Numeric)
    else:  # dates are stored as ISO text, which sorts by time
        left, right = case((value.kind == "string", func.lower(value.text))), literal(wanted.lower(), Text)
    return left > right if item.op == "gt" else left < right


def _equals(value: _Value, wanted: str) -> Clause:
    """Ignores case, treats 5 and 5.0 as equal, and matches a list when one of its items is the value."""
    options: list[Clause] = [
        func.lower(value.text) == wanted.lower(),
        and_(value.kind == "array", value.json.has_key(wanted)),
    ]
    if _NUMBER.match(wanted):
        options.append(value.number == literal(Decimal(wanted), Numeric))
    return or_(*options)


def _column_filter(item: FieldFilter) -> Clause:
    column, wanted = _COLUMNS[item.field], item.value.strip()
    match item.op:
        case "empty":  # these columns always have a value
            return literal_column("false")
        case "not_empty":
            return literal_column("true")
        case "contains":
            return cast(column, Text).icontains(wanted, autoescape=True)
    typed: Decimal | datetime | str = wanted
    if item.field == "confidence":
        if not _NUMBER.match(wanted):
            raise ValueError("Confidence is compared with a number between 0 and 1.")
        typed = Decimal(wanted)
        column = cast(column, Numeric)
    elif item.field == "created_at":
        try:
            moment = datetime.fromisoformat(wanted)
        except ValueError:
            raise ValueError("Write the date as 2026-12-31 or 2026-12-31T18:00.") from None
        typed = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    match item.op:
        case "equals":
            return column == typed
        case "not_equals":
            return column != typed
        case "gt":
            return column > typed
        case _:
            return column < typed
