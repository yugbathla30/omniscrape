"""Working out the columns of the results table from the records themselves."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import case, column, func, literal_column, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Text

from omniscrape.contracts import SchemaSpec
from omniscrape.db.models import ExtractedRecord
from omniscrape.enums import FieldType
from omniscrape.schemas import ColumnInfo

SAMPLE = 500
MAX_COLUMNS = 200
_DATE = r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}.*)?$"
_SCHEMA_TYPES = {
    FieldType.NUMBER: "number",
    FieldType.CURRENCY: "number",
    FieldType.DATE: "date",
    FieldType.URL: "url",
    FieldType.IMAGE: "url",
    FieldType.BOOLEAN: "boolean",
    FieldType.LIST: "list",
}


_ACRONYMS = frozenset(
    [
        "url",
        "id",
        "sku",
        "isbn",
        "cik",
        "cusip",
        "isin",
        "etf",
        "api",
        "gdp",
        "ipo",
        "usd",
        "eur",
        "inr",
        "ath",
        "atl",
        "doi",
    ]
)


def label_for(key: str) -> str:
    words = key.replace("_", " ").replace("-", " ").split()
    text = " ".join(word.upper() if word.lower() in _ACRONYMS else word for word in words)
    return text[:1].upper() + text[1:] or key


async def columns_for(
    session: AsyncSession, sample: Sequence[uuid.UUID], schema: SchemaSpec | None
) -> list[ColumnInfo]:
    """The schema's fields first, also when nothing was found for them, then other keys by how common they are.

    Only counts and types leave the database, because a record can hold a whole article.
    """
    entries = (
        func.jsonb_each(ExtractedRecord.data)
        .table_valued("key", column("value", JSONB))
        .render_derived(name="entry")
    )
    kind, text = (
        func.jsonb_typeof(entries.c.value),
        entries.c.value.op("#>>", return_type=Text())(literal_column("'{}'::text[]")),
    )
    column_type = case(
        (kind == "array", "list"),
        (kind != "string", kind),
        (func.left(text, 40).regexp_match(_DATE), "date"),
        (func.left(text, 2100).regexp_match(r"^https?://\S+$", flags="i"), "url"),
        else_="text",
    ).label("type")
    has_value = entries.c.value.not_in(
        [literal_column(f"'{empty}'::jsonb") for empty in ("null", '""', "[]", "{}")]
    )
    found: dict[str, dict[str, int]] = defaultdict(dict)
    if sample:
        rows = await session.execute(
            select(entries.c.key, column_type, func.count())
            .select_from(ExtractedRecord)
            .join(entries, literal_column("true"))
            .where(ExtractedRecord.id.in_(sample), has_value)
            .group_by(entries.c.key, column_type)
        )
        for key, name, count in rows:
            found[key][name] = count
    fields = {field.name: field for field in schema.fields} if schema else {}
    rest = sorted(
        (key for key in found if key not in fields), key=lambda key: (-sum(found[key].values()), key)
    )
    columns = []
    for key in [*fields, *rest][:MAX_COLUMNS]:
        types = found.get(key)
        seen_type = (
            max(types, key=lambda name: (types[name], name))
            if types
            else _SCHEMA_TYPES.get(fields[key].type, "text")
        )
        coverage = sum(types.values()) / len(sample) if types else 0.0
        columns.append(ColumnInfo(key=key, label=label_for(key), type=seen_type, coverage=round(coverage, 3)))
    return columns
