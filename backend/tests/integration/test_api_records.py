from __future__ import annotations

import json
import time
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import insert, text
from test_api_support import (
    Account,
    add_bot,
    add_job,
    add_page,
    add_records,
    anna_fixture,  # noqa: F401
    app_fixture,  # noqa: F401
    ben_fixture,  # noqa: F401
)

from omniscrape.db.base import utcnow
from omniscrape.db.models import AuditLog, ExtractedRecord

pytestmark = pytest.mark.integration

PLAN = {
    "extraction_schema": {
        "entity": "job_opening",
        "fields": [
            {"name": name, "type": kind}
            for name, kind in (
                ("title", "text"),
                ("salary", "currency"),
                ("posted", "date"),
                ("bonus", "number"),
            )
        ],
    }
}


@pytest.fixture
async def job(db, anna: Account):
    return await add_job(db, anna.user, plan=PLAN)


async def titles(account: Account, job: Any, **params: Any) -> list[Any]:
    if "filters" in params:
        params["filters"] = json.dumps(params["filters"])
    page = await account.ok(
        "GET", "/records", params={"job_id": str(job.id), "sort": "title", "order": "asc"} | params
    )
    assert page["total"] == len(page["items"])
    return [item["data"].get("title") for item in page["items"]]


async def test_list_filters_and_paging(db, anna: Account, job):
    bot = await add_bot(db, job)
    await add_records(db, job, {"title": "Welder"}, {"title": "Nurse"}, bot_id=bot.id)
    await add_records(db, job, {"title": "Copy"}, status="duplicate")
    await add_records(db, job, {"title": "Broken"}, status="invalid", method="llm")
    await add_records(db, job, {"title": "News"}, record_type="article")
    assert await titles(anna, job) == ["Broken", "Copy", "News", "Nurse", "Welder"]
    assert await titles(anna, job, record_type="article") == ["News"]
    assert await titles(anna, job, status=["invalid", "duplicate"]) == ["Broken", "Copy"]
    assert await titles(anna, job, bot_id=str(bot.id)) == ["Nurse", "Welder"]
    assert await titles(anna, job, method="llm") == ["Broken"]
    page = await anna.ok(
        "GET",
        "/records",
        params={"job_id": str(job.id), "sort": "title", "order": "asc", "limit": 2, "offset": 2},
    )
    assert (page["total"], [item["data"]["title"] for item in page["items"]]) == (5, ["News", "Nurse"])
    beyond = await anna.ok("GET", "/records", params={"job_id": str(job.id), "offset": 50})
    assert (beyond["total"], beyond["items"]) == (5, []) and beyond["columns"]
    assert (await anna.ok("GET", "/records"))["total"] == 5  # every job of mine


async def test_sorting_numbers_as_numbers_and_empty_values_last(db, anna: Account, job):
    values = [10, 9.5, "100", None, "", "n/a", -3, "Apply", [], 2]
    await add_records(
        db, job, *({"title": str(value), "salary": value} for value in values), {"title": "missing"}
    )

    async def order(direction: str) -> list[Any]:
        page = await anna.ok(
            "GET", "/records", params={"job_id": str(job.id), "sort": "salary", "order": direction}
        )
        return [item["data"].get("salary") for item in page["items"]]

    up, down = await order("asc"), await order("desc")
    assert up[:7] == [-3, 2, 9.5, 10, "100", "Apply", "n/a"]
    assert down[:7] == ["100", 10, 9.5, 2, -3, "n/a", "Apply"]
    assert all(not value for value in up[7:] + down[7:])


async def test_sorting_by_record_columns(db, anna: Account, job):
    for title, confidence, url, age in (
        ("a", 0.2, "https://z.example", 3),
        ("b", 0.9, "https://m.example", 1),
        ("c", 0.5, "https://a.example", 2),
    ):
        await add_records(
            db,
            job,
            {"title": title},
            confidence=confidence,
            source_url=url,
            created_at=utcnow() - timedelta(hours=age),
        )
    assert await titles(anna, job, sort="confidence") == ["a", "c", "b"]
    assert await titles(anna, job, sort="source_url") == ["c", "b", "a"]
    assert await titles(anna, job, sort="created_at", order="desc") == ["b", "c", "a"]
    assert await titles(
        anna, job, sort="confidence", filters=[{"field": "confidence", "op": "gt", "value": "0.4"}]
    ) == ["c", "b"]
    since = (utcnow() - timedelta(minutes=150)).isoformat()
    assert await titles(anna, job, filters=[{"field": "created_at", "op": "gt", "value": since}]) == [
        "b",
        "c",
    ]
    assert await titles(
        anna, job, filters=[{"field": "source_url", "op": "contains", "value": "M.EXAMPLE"}]
    ) == ["b"]
    assert await titles(
        anna, job, filters=[{"field": "source_url", "op": "equals", "value": "https://a.example"}]
    ) == ["c"]


@pytest.mark.parametrize(
    ("op", "field", "value", "expected"),
    [
        ("contains", "title", "ENGIN", ["engine 5", "Engineer"]),
        ("contains", "title", "%", []),
        ("contains", "tags", "py", ["Engineer"]),
        ("equals", "title", "engineer", ["Engineer"]),
        ("equals", "salary", "50.0", ["Engineer"]),
        ("equals", "tags", "python", ["Engineer"]),
        ("equals", "remote", "true", ["Engineer"]),
        ("not_equals", "salary", "50", ["Cook", "engine 5"]),
        ("gt", "salary", "9", ["engine 5", "Engineer"]),
        ("lt", "salary", "60", ["Engineer"]),
        ("gt", "posted", "2026-06-01", ["engine 5"]),
        ("empty", "salary", "", ["Cook"]),
        ("not_empty", "salary", "", ["engine 5", "Engineer"]),
        ("empty", "tags", "", ["Cook", "engine 5"]),
        ("equals", "no such field", "x", []),
        ("equals", "title'); drop table users; --", "'; drop table users; --", []),
    ],
)  # fmt: skip
async def test_field_filters(db, anna: Account, job, op, field, value, expected):
    await add_records(
        db, job,
        {"title": "Engineer", "salary": 50, "posted": "2026-05-01", "tags": ["python", "sql"], "remote": True},
        {"title": "engine 5", "salary": "100", "posted": "2026-07-01T10:00:00Z", "tags": []},
        {"title": "Cook", "salary": None, "posted": ""},
    )  # fmt: skip
    assert await titles(anna, job, filters=[{"field": field, "op": op, "value": value}]) == expected
    await anna.ok("GET", "/records", params={"job_id": str(job.id), "sort": field})


async def test_bad_filters_are_explained(anna: Account, job):
    async def problem(filters: str) -> str:
        return await anna.error("GET", "/records", 422, params={"job_id": str(job.id), "filters": filters})

    assert "Filters are not valid" in await problem("[{")
    assert "Filters are not valid" in await problem('[{"field": "a", "op": "like"}]')
    assert "at most 20" in await problem(json.dumps([{"field": "a", "op": "empty"}] * 21))
    assert "Enter a value" in await problem('[{"field": "a", "op": "gt"}]')
    assert "2026-12-31" in await problem('[{"field": "created_at", "op": "gt", "value": "soon"}]')
    assert "between 0 and 1" in await problem('[{"field": "confidence", "op": "equals", "value": "high"}]')
    await anna.error("GET", "/records", 422, params={"order": "sideways"})


async def test_search_looks_at_values_only(db, anna: Account, job):
    await add_records(
        db,
        job,
        {"title": "Deep", "address": {"city": "Zürich", "geo": [{"lat": 47.37}]}},
        {"title": 'Say "hi" \\ bye'},
        {"title": "100% remote"},
        {"title": "Line\nbreak"},
    )
    await add_records(db, job, {"title": "Linked"}, source_url="https://example.com/special-path")
    assert await titles(anna, job, search="zÜRICH") == ["Deep"]
    assert await titles(anna, job, search="47.37") == ["Deep"]
    assert await titles(anna, job, search="address") == []  # a key
    assert await titles(anna, job, search='"hi" \\') == ['Say "hi" \\ bye']
    assert await titles(anna, job, search="100%") == ["100% remote"]
    assert await titles(anna, job, search="_") == []
    assert await titles(anna, job, search="special-PATH") == ["Linked"]


async def test_columns_put_the_schema_first(db, anna: Account, job):
    await add_records(
        db,
        job,
        {"title": "A", "salary": 5, "posted": "2026-01-01", "link": "https://x.example"},
        {
            "title": "B",
            "salary": 6.5,
            "tags": ["x"],
            "link": "HTTP://y.example/z",
            "place": {"city": "X"},
            "open": True,
            "note": None,
        },
    )
    columns = (await anna.ok("GET", "/records", params={"job_id": str(job.id)}))["columns"]
    assert [(c["key"], c["label"], c["type"], c["coverage"]) for c in columns] == [
        ("title", "Title", "text", 1.0), ("salary", "Salary", "number", 1.0), ("posted", "Posted", "date", 0.5), ("bonus", "Bonus", "number", 0.0),
        ("link", "Link", "url", 1.0), ("open", "Open", "boolean", 0.5), ("place", "Place", "object", 0.5), ("tags", "Tags", "list", 0.5),
    ]  # fmt: skip
    await add_records(db, job, {"headline": "X"}, record_type="article")
    columns = (await anna.ok("GET", "/records", params={"job_id": str(job.id), "record_type": "article"}))[
        "columns"
    ]
    assert [c["key"] for c in columns] == ["headline"]


async def test_facets(db, anna: Account, ben: Account, job):
    bot = await add_bot(db, job, name="Finder")
    await add_records(db, job, {"a": 1}, {"a": 2}, bot_id=bot.id)
    await add_records(db, job, {"a": 3}, record_type="article", status="duplicate", method="json_ld")
    facets = await anna.ok("GET", "/records/facets", params={"job_id": str(job.id)})
    assert facets == {
        "record_types": {"job_opening": 2, "article": 1}, "statuses": {"valid": 2, "duplicate": 1}, "methods": {"selectors": 2, "json_ld": 1},
        "bots": [{"id": str(bot.id), "name": "Finder", "bot_type": "discovery", "count": 2}],
    }  # fmt: skip
    await ben.error("GET", "/records/facets", 404, params={"job_id": str(job.id)})
    assert (await ben.ok("GET", "/records/facets"))["record_types"] == {}


async def test_record_detail_and_delete(db, anna: Account, ben: Account, job):
    page = await add_page(db, job, title="Openings")
    [original] = await add_records(db, job, {"title": "A"}, page_id=page.id, raw_data={"title": " A "})
    [copy, other] = await add_records(
        db, job, {"title": "A"}, {"title": "A."}, status="duplicate", duplicate_of=original.id
    )
    detail = await anna.ok("GET", f"/records/{original.id}")
    assert detail["page"]["title"] == "Openings" and detail["raw_data"] == {"title": " A "}
    assert {item["id"] for item in detail["duplicates"]} == {str(copy.id), str(other.id)}
    assert {item["id"] for item in (await anna.ok("GET", f"/records/{copy.id}"))["duplicates"]} == {
        str(original.id),
        str(other.id),
    }
    await ben.error("GET", f"/records/{original.id}", 404)
    await ben.error("DELETE", f"/records/{original.id}", 404)
    await anna.ok("DELETE", f"/records/{original.id}", 204)
    await anna.error("GET", f"/records/{original.id}", 404)
    assert (await db.scalars(AuditLog.__table__.select().with_only_columns(AuditLog.action))).all() == [
        "record.deleted"
    ]


async def test_records_of_others_stay_hidden(db, anna: Account, ben: Account, job):
    await add_records(db, job, {"title": "Mine"})
    await ben.error("GET", "/records", 404, params={"job_id": str(job.id)})
    assert (await ben.ok("GET", "/records"))["total"] == 0


ROWS = 20_000


async def test_twenty_thousand_records_stay_fast(db, anna: Account, job):
    now = utcnow()
    rows = [
        {
            "id": uuid.uuid4(), "job_id": job.id, "record_type": "job_opening" if n % 4 else "article", "source_url": f"https://example.com/jobs/{n}", "method": "selectors", "fingerprint": f"{n:032}", "status": "valid" if n % 10 else "duplicate",
            "data": {"title": f"Opening {n}", "salary": n * 37 % 90_000, "posted": f"2026-{n % 12 + 1:02}-{n % 28 + 1:02}", "location": {"city": f"City {n % 300}"}, "requirements": [f"skill {n % 50}", "teamwork"], "description": "Lorem ipsum dolor sit amet " * 12},
            "created_at": now - timedelta(seconds=n),
        }
        for n in range(ROWS)
    ]  # fmt: skip
    for start in range(0, ROWS, 2000):
        await db.execute(insert(ExtractedRecord), rows[start : start + 2000])
    await db.commit()
    await db.execute(text("analyze extracted_records"))
    await db.commit()
    queries: dict[str, dict[str, Any]] = {
        "first page": {},
        "last page": {"offset": ROWS - 50},
        "one type and status": {"record_type": "job_opening", "status": "valid"},
        "sort by number": {"sort": "salary"},
        "search": {"search": "City 299"},
        "search everywhere": {"search": "lorem"},
        "search without hits": {"search": "nothing like this"},
        "filter and sort": {
            "sort": "posted",
            "filters": json.dumps(
                [
                    {"field": "salary", "op": "gt", "value": "45000"},
                    {"field": "title", "op": "contains", "value": "9"},
                ]
            ),
        },
    }
    timings = {}
    for name, params in queries.items():
        started = time.perf_counter()
        page = await anna.ok("GET", "/records", params={"job_id": str(job.id)} | params)
        timings[name] = round((time.perf_counter() - started) * 1000)
        assert page["total"] or name == "search without hits"
    started = time.perf_counter()
    await anna.ok("GET", "/records/facets", params={"job_id": str(job.id)})
    timings["facets"] = round((time.perf_counter() - started) * 1000)
    print(f"\n/records with {ROWS} records, ms: {timings}")
    assert max(timings.values()) < 2000, timings  # generous, because the test machine is shared
