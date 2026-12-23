"""Find the records inside any JSON value: API responses and state that pages embed in scripts."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from omniscrape.extraction.schema_match import (
    Found,
    SchemaProfile,
    is_another_kind,
    judge,
    map_object,
    strong_fields,
)
from omniscrape.extraction.text import tokens

_GOOD = frozenset(
    [
        "result",
        "item",
        "data",
        "job",
        "record",
        "entry",
        "hit",
        "product",
        "node",
        "posting",
        "opening",
        "listing",
        "article",
        "post",
        "event",
        "document",
        "row",
        "list",
        "vacancy",
        "value",
        "content",
        "edge",
        "collection",
        "offer",
        "review",
        "user",
        "member",
        "place",
        "feature",
    ]
)
_BAD = frozenset(
    [
        "facet",
        "filter",
        "menu",
        "nav",
        "navigation",
        "link",
        "breadcrumb",
        "category",
        "language",
        "locale",
        "error",
        "ad",
        "meta",
        "tag",
        "sort",
        "option",
        "setting",
        "config",
        "translation",
        "header",
        "footer",
        "aggregation",
        "bucket",
        "permission",
        "role",
        "column",
        "field",
        "schema",
        "script",
        "style",
        "icon",
        "image",
        "media",
        "photo",
        "asset",
        "variant",
        "include",
        "suggestion",
        "related",
        "recommendation",
        "similar",
        "redirect",
        "route",
        "experiment",
        "flag",
        "feature_flag",
        "tab",
        "banner",
        "social",
    ]
)
_ID_KEY = re.compile(r"^(?:[a-z]{0,12}[-_:])?[\da-f-]{1,40}$", re.I)
_BUDGET = 60_000


@dataclass(slots=True)
class RecordArray:
    path: str
    items: list[dict[str, Any]]
    score: float
    holder: Mapping[str, Any] | None = (
        None  # the object that contains the list, where totals and cursors live
    )


def find_arrays(payload: Any) -> list[RecordArray]:
    """Every list of similar objects in the payload, the most record-like first."""
    arrays: list[RecordArray] = []
    queue: list[tuple[Any, str, int, Mapping[str, Any] | None]] = [(payload, "", 0, None)]
    for visited, (value, path, depth, holder) in enumerate(queue):
        if visited > _BUDGET or depth > 12:
            break
        if isinstance(value, list):
            items = [unwrap(item) for item in value if isinstance(item, dict)]
            if items and len(items) >= len(value) * 0.7:
                arrays.append(RecordArray(path or "$", items, _score(path, items, depth), holder))
            table = _zip_rows(value, holder)
            if table:
                arrays.append(RecordArray(path or "$", table, _score(path, table, depth), holder))
            for index, item in enumerate(value[:50]):
                if isinstance(item, (dict, list)):
                    queue.append((item, f"{path}[{index}]", depth + 1, holder))
        elif isinstance(value, dict):
            columns = _from_columns(value)
            if columns:
                arrays.append(RecordArray(path or "$", columns, _score(path, columns, depth) * 1.3, holder))
            keyed = _keyed_objects(value)
            if keyed:
                arrays.append(RecordArray(path or "$", keyed, _score(path, keyed, depth) * 0.9, holder))
            for key, item in list(value.items())[:500]:
                if isinstance(item, (dict, list)) and item:
                    queue.append((item, f"{path}.{key}" if path else str(key), depth + 1, value))
    arrays.sort(key=lambda array: -array.score)
    return arrays


def unwrap(item: dict[str, Any]) -> dict[str, Any]:
    """Look through envelopes: GraphQL {node}, Elasticsearch {_source}, JSON:API {id, type, attributes}."""
    if len(item) <= 3 and isinstance(item.get("node"), dict):
        return item["node"]
    if isinstance(item.get("_source"), dict):
        return {"_id": item.get("_id"), **item["_source"]} if item.get("_id") is not None else item["_source"]
    attributes = item.get("attributes")
    if isinstance(attributes, dict) and ("type" in item or "id" in item) and len(attributes) >= 2:
        return {**{key: value for key, value in item.items() if key != "attributes"}, **attributes}
    if len(item) == 1:
        only = next(iter(item.values()))
        if isinstance(only, dict) and len(only) >= 3:
            return only
    return item


def _zip_rows(rows: list[Any], holder: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """{"columns": ["a", "b"], "rows": [[1, 2]]} and bare row lists whose first row holds the names."""
    if len(rows) < 2 or not all(isinstance(row, list) for row in rows[:20]):
        return []
    names: Any = (
        next(
            (
                holder[key]
                for key in ("columns", "fields", "headers", "header", "cols")
                if isinstance(holder.get(key), list)
            ),
            None,
        )
        if holder
        else None
    )
    if names and isinstance(names[0], dict):
        names = [
            name.get("name") or name.get("label") or name.get("title")
            for name in names
            if isinstance(name, dict)
        ]
    body = rows
    if (
        not names
        and all(isinstance(name, str) and 0 < len(name) < 60 for name in rows[0])
        and any(not isinstance(value, str) for value in rows[1])
    ):
        names, body = rows[0], rows[1:]
    if (
        not names
        and holder is None
        and len(rows[0]) >= 3
        and all(_is_scalar_row(row, len(rows[0])) for row in rows[:20])
    ):
        names = [
            f"column_{i}" for i in range(1, len(rows[0]) + 1)
        ]  # price candles and the like come without names
    if not names or not all(isinstance(name, str) for name in names) or len(names) != len(rows[-1]):
        return []
    return [dict(zip(names, row, strict=False)) for row in body if isinstance(row, list)]


def _is_scalar_row(row: Any, width: int) -> bool:
    return (
        isinstance(row, list)
        and len(row) == width
        and not any(isinstance(cell, (dict, list)) for cell in row)
    )


def _from_columns(value: dict[str, Any]) -> list[dict[str, Any]]:
    """{"date": [...], "form": [...], "url": [...]}: one list per column, as in SEC filings and chart data."""
    columns = {
        key: cells
        for key, cells in list(value.items())[:200]
        if isinstance(cells, list)
        and len(cells) >= 2
        and not any(isinstance(cell, (dict, list)) for cell in cells[:20])
    }
    if len(columns) < 3:
        return []
    lengths = [len(cells) for cells in columns.values()]
    height = max(set(lengths), key=lengths.count)
    columns = {key: cells for key, cells in columns.items() if len(cells) == height}
    if len(columns) < 3 or len(columns) < len(value) * 0.6:
        return []
    return [dict(zip(columns, row, strict=True)) for row in zip(*columns.values(), strict=True)]


def _keyed_objects(value: dict[str, Any]) -> list[dict[str, Any]]:
    """{"101": {...}, "102": {...}} is a list with ids as keys."""
    if len(value) < 3:
        return []
    sample = list(value.items())[:20]
    if not all(isinstance(item, dict) and len(item) >= 2 for _, item in sample) or not all(
        _ID_KEY.match(str(key)) for key, _ in sample
    ):
        return []
    first = set(sample[0][1])
    if any(len(first & set(item)) < len(first) * 0.5 for _, item in sample):
        return []
    return [
        {"id": key, **item} if "id" not in item else item
        for key, item in value.items()
        if isinstance(item, dict)
    ]


def _score(path: str, items: list[dict[str, Any]], depth: int) -> float:
    sample = items[:20]
    keys = [set(item) for item in sample]
    width = sum(map(len, keys)) / len(keys)
    shared = len(set.intersection(*keys)) / max(1.0, width) if len(keys) > 1 else 1.0
    if width < 2:
        return 0.0
    score = min(len(items), 50) ** 0.5 * min(width, 14) * (0.4 + 0.6 * shared) * 0.93**depth
    name = re.sub(r"\[\d+\]", "", path).rsplit(".", 1)[-1]
    words = set(tokens(name))
    if words & _GOOD:
        score *= 1.5
    if words & _BAD:
        score *= 0.25
    if "[" in path:  # a list inside a record
        score *= 0.4
    return score


def map_items(
    items: list[dict[str, Any]], profile: SchemaProfile, base: str
) -> Iterator[tuple[dict[str, Any], dict[str, Found], float]]:
    """Items that fill the schema, with the matched fields and the confidence."""
    for item in items:
        found = map_object(item, profile, base)
        confidence = judge(profile, {name: value.score for name, value in found.items()})
        if confidence:
            yield item, found, confidence


def best_mapped(
    arrays: list[RecordArray], profile: SchemaProfile, base: str, *, limit: int = 5000
) -> tuple[RecordArray, list[tuple[dict[str, Any], dict[str, Found], float]]] | None:
    """The array whose items fit the schema best. At least half of its items have to fit."""
    best = None
    best_quality = 0.0
    for array in arrays[:12]:
        sample = list(map_items(array.items[:12], profile, base))
        if len(sample) < max(1, min(12, len(array.items)) * 0.5):
            continue
        quality = (
            sum(confidence * len(found) for _, found, confidence in sample)
            / len(sample)
            * min(len(array.items), 50) ** 0.35
            * (0.5 if "[" in array.path else 1.0)
        )
        name = re.sub(r"\[\d+\]", "", array.path).rsplit(".", 1)[-1]
        if is_another_kind(profile, name) and not any(
            strong_fields(profile, {field: value.score for field, value in found.items()}) >= 2
            for _, found, _ in sample
        ):
            continue
        if quality > best_quality:
            best, best_quality = array, quality
    if not best:
        return None
    return best, list(map_items(best.items[:limit], profile, base))
