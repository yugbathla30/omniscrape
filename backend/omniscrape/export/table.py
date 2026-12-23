"""Turning nested records into rows: which columns there are, what type each has, and the values."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from omniscrape.contracts import SchemaSpec

ColumnType = Literal["text", "integer", "number", "boolean", "json", "timestamp"]
Cell = str | int | float | bool | datetime | None

METADATA: dict[str, ColumnType] = {
    "_record_id": "text",
    "_record_type": "text",
    "_source_url": "text",
    "_crawled_at": "timestamp",
    "_bot": "text",
    "_method": "text",
    "_confidence": "number",
    "_job_id": "text",
}
OVERFLOW = "_other_fields"  # JSON with whatever did not get a column of its own
MAX_COLUMNS = 1000  # PostgreSQL allows 1600 and SQLite 2000
MAX_TRACKED_KEYS = 5000
MAX_DEPTH = 6
MAX_BIGINT = 2**63 - 1
# PostgreSQL refuses these as column names.
_SYSTEM_COLUMNS = {"tableoid", "xmin", "cmin", "xmax", "cmax", "ctid"}


@dataclass(frozen=True, slots=True)
class Column:
    key: str  # dotted path in the data, or a metadata name
    name: str  # heading, unique within the table
    type: ColumnType


def dump_json(value: Any) -> str:
    """Compact JSON. Numbers too large for a float become null, because JSON has no infinity."""
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False, default=str)
    except ValueError:
        return json.dumps(_finite(value), ensure_ascii=False, separators=(",", ":"), default=str)


def _finite(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_finite(item) for item in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


def flatten(data: dict[str, Any]) -> dict[str, Any]:
    """{"a": {"b": 1}} becomes {"a.b": 1}. Lists, and objects nested very deeply, stay whole."""
    flat: dict[str, Any] = {}

    def walk(prefix: str, value: Any, depth: int) -> None:
        if isinstance(value, dict) and value and depth < MAX_DEPTH:
            for key, item in value.items():
                walk(f"{prefix}.{key}" if prefix else key, item, depth + 1)
            return
        name, number = prefix, 2
        while name in flat:  # {"a.b": 1, "a": {"b": 2}}
            name, number = f"{prefix}_{number}", number + 1
        flat[name] = value

    if data:
        walk("", data, 0)
    return flat


def _type_of(value: Any) -> ColumnType:
    match value:
        case bool():
            return "boolean"
        case int():
            return "integer" if abs(value) <= MAX_BIGINT else "number"
        case float():
            return "number"
        case dict() | list():
            return "json"
        case _:
            return "text"


class Survey:
    """First pass over the records: which keys occur, how often, and with what types."""

    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()
        self.types: dict[str, set[ColumnType]] = {}
        self.untracked = False

    def add(self, data: dict[str, Any]) -> None:
        for key, value in flatten(data).items():
            if key not in self.types:
                if len(self.types) >= MAX_TRACKED_KEYS:
                    self.untracked = True
                    continue
                self.types[key] = set()
            self.counts[key] += 1
            if value is not None:
                self.types[key].add(_type_of(value))

    def add_all(self, records: Iterable[dict[str, Any]]) -> None:
        for data in records:
            self.add(data)

    def column_type(self, key: str) -> ColumnType:
        types = self.types.get(key) or {"text"}
        if types == {"integer", "number"}:
            return "number"
        return next(iter(types)) if len(types) == 1 else "text"


def plan_columns(
    survey: Survey, schema: SchemaSpec | None, fields: Sequence[str], include_metadata: bool
) -> list[Column]:
    """Columns in reading order: the chosen fields, or the schema's fields and then the most common others."""
    keys = list(survey.types)
    if fields:
        ordered: list[str] = []
        for wanted in dict.fromkeys(fields):
            ordered += sorted(key for key in keys if belongs_to(key, wanted)) or [wanted]
        ordered = list(dict.fromkeys(ordered))
    else:
        rank = {spec.name: position for position, spec in enumerate(schema.fields)} if schema else {}
        top_counts: Counter[str] = Counter()
        for key in keys:
            top = key.split(".", 1)[0]
            top_counts[top] = max(top_counts[top], survey.counts[key])

        def position(key: str) -> tuple[int, int, str, str]:
            top = key.split(".", 1)[0]
            return rank.get(top, len(rank)), -top_counts[top], top, key

        ordered = sorted(keys, key=position)
    overflow = survey.untracked
    if len(ordered) > MAX_COLUMNS:
        kept = set(sorted(ordered, key=lambda key: -survey.counts[key])[:MAX_COLUMNS])
        ordered, overflow = [key for key in ordered if key in kept], True
    columns = [(key, survey.column_type(key)) for key in ordered]
    metadata = list(METADATA.items()) if include_metadata else []
    names = _unique([key for key, _ in columns], taken={*(key for key, _ in metadata), OVERFLOW})
    planned = [Column(key, name, kind) for (key, kind), name in zip(columns, names, strict=True)]
    if overflow:
        planned.append(Column(OVERFLOW, OVERFLOW, "json"))
    return planned + [Column(key, key, kind) for key, kind in metadata]


def belongs_to(key: str, field: str) -> bool:
    return key == field or key.startswith(f"{field}.")


def _unique(names: Iterable[str], taken: set[str]) -> list[str]:
    result = []
    for name in names:
        candidate, number = name, 2
        while candidate in taken:
            candidate, number = f"{name}_{number}", number + 1
        taken.add(candidate)
        result.append(candidate)
    return result


class RowBuilder:
    """Second pass: one list of cells per record, in column order."""

    def __init__(self, columns: Sequence[Column], fields: Sequence[str], metadata: bool):
        split = len(METADATA) if metadata else 0
        self.columns = columns
        self._data = columns[: len(columns) - split]
        self._metadata = columns[len(columns) - split :]
        self._known = {column.key for column in self._data}
        self._fields = fields

    def row(self, data: dict[str, Any], metadata: dict[str, Cell]) -> list[Cell]:
        flat = flatten(data)
        cells: list[Cell] = []
        for column in self._data:
            if column.key == OVERFLOW and column.name == OVERFLOW:
                rest = {
                    k: v
                    for k, v in flat.items()
                    if k not in self._known
                    and (not self._fields or any(belongs_to(k, f) for f in self._fields))
                }
                cells.append(dump_json(rest) if rest else None)
            else:
                cells.append(_cell(flat.get(column.key), column.type))
        return cells + [metadata[column.key] for column in self._metadata]


def _cell(value: Any, kind: ColumnType) -> Cell:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return None
    if isinstance(value, dict | list) or kind == "json":
        return dump_json(value)
    if kind == "text" and not isinstance(value, str):
        return str(value).lower() if isinstance(value, bool) else str(value)
    return value


def sql_names(names: Iterable[str]) -> list[str]:
    """Column names that are safe and unique in PostgreSQL (63 bytes) and SQLite (ignores case)."""
    result: list[str] = []
    used = set(_SYSTEM_COLUMNS)
    for raw in names:
        name = (
            raw
            if raw in METADATA or raw == OVERFLOW
            else re.sub(r"\W+", "_", raw.lower()).strip("_") or "field"
        )
        candidate, number = _clip(name, 63), 2
        while candidate in used:
            suffix = f"_{number}"
            candidate, number = _clip(name, 63 - len(suffix)) + suffix, number + 1
        used.add(candidate)
        result.append(candidate)
    return result


def _clip(text: str, size: int) -> str:
    return text.encode()[:size].decode(errors="ignore")


def slug(text: str, fallback: str = "records", size: int = 60) -> str:
    """Letters, digits and hyphens only: safe in a file name, a header and, with underscores, a table name."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:size].strip("-") or fallback
