"""Every format, written by the real runner and read back with an independent reader."""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import orjson
import psycopg
import pytest
from openpyxl import load_workbook
from psycopg.rows import dict_row
from psycopg.sql import SQL, Identifier
from pydantic import SecretStr
from sqlalchemy.engine import make_url
from test_api_support import (
    MISSING,
    Account,
    add_bot,
    add_job,
    add_page,
    add_records,
    anna_fixture,  # noqa: F401
    app_fixture,  # noqa: F401
    ben_fixture,  # noqa: F401
)

from omniscrape.config import get_settings
from omniscrape.db.models import ExportJob
from omniscrape.export import runner, writers
from omniscrape.export.runner import run_export
from omniscrape.orchestration.events import channel_for
from omniscrape.orchestration.storage import BlobStore

pytestmark = pytest.mark.integration

CRAWLED = datetime(2026, 5, 1, 12, 30, tzinfo=UTC)
DATA = [
    {"title": "Ingenieur für Straßenbau", "salary": 52000, "rate": 12.5, "remote": True, "place": {"city": "Köln", "geo": {"lat": 50.9}}, "tags": ["a", "b"], "note": "line\nbreak, \"quoted\"; it's"},
    {"title": "=HYPERLINK(\"https://evil.example\",\"x\")", "salary": -5, "rate": 3, "remote": False, "place": {"city": "Paris"}, "tags": [], "note": "-12.5"},
    {"title": "@SUM(1)", "salary": None, "extra field": "+1 555 0100", "note": "\\! touch omni_was_here"},
    {"title": "'); select 1/0; --", "note": "\\.\n\\q"},
]  # fmt: skip


@pytest.fixture
async def job(db, anna: Account):
    schema = {"extraction_schema": {"fields": [{"name": "title"}, {"name": "salary", "type": "number"}]}}
    job = await add_job(db, anna.user, name="Openings: Köln / 2026", plan=schema)
    page = await add_page(db, job, fetched_at=CRAWLED)
    bot = await add_bot(db, job, name="Finder")
    for item in DATA:
        await add_records(db, job, item, page_id=page.id, bot_id=bot.id)
    await add_records(db, job, {"title": "A duplicate"}, status="duplicate")
    return job


async def export(
    account: Account, job: Any, format: str, status: str = "completed", **options: Any
) -> dict[str, Any]:
    created = await account.ok(
        "POST", "/exports", 201, json={"job_id": str(job.id), "format": format, "options": options}
    )
    assert created["status"] == "queued" and created["job_name"] == job.name
    await run_export(uuid.UUID(created["id"]))
    items = (await account.ok("GET", "/exports", params={"job_id": str(job.id)}))["items"]
    [finished] = [item for item in items if item["id"] == created["id"]]
    assert finished["status"] == status, finished["error"]
    return finished


async def download(account: Account, job: Any, format: str, **options: Any) -> bytes:
    finished = await export(account, job, format, **options)
    response = await account.client.get(f"/exports/{finished['id']}/download")
    assert response.status_code == 200
    assert len(response.content) == finished["file_size"]
    assert response.headers["content-disposition"] == f'attachment; filename="{finished["file_name"]}"'
    assert response.headers["x-content-type-options"] == "nosniff"
    return response.content


async def test_json(anna: Account, job):
    content = await download(anna, job, "json")
    records = json.loads(content)
    assert [
        {key: value for key, value in record.items() if not key.startswith("_")} for record in records
    ] == DATA
    first = records[0]
    assert (
        first["_record_type"],
        first["_bot"],
        first["_method"],
        first["_confidence"],
        first["_job_id"],
    ) == ("job_opening", "Finder", "selectors", 0.9, str(job.id))
    assert (
        first["_source_url"] == "https://example.com/jobs"
        and datetime.fromisoformat(first["_crawled_at"]) == CRAWLED
    )
    assert "Köln".encode() in content


async def test_jsonl_without_metadata(anna: Account, job):
    lines = (await download(anna, job, "jsonl", include_metadata=False)).decode().splitlines()
    assert [json.loads(line) for line in lines] == DATA


async def test_csv(anna: Account, job):
    rows = list(csv.reader(io.StringIO((await download(anna, job, "csv")).decode(), newline="")))
    heading, body = rows[0], [dict(zip(rows[0], row, strict=True)) for row in rows[1:]]
    assert heading[:2] == ["title", "salary"]  # the schema's order
    assert heading[-8:] == [
        "_record_id",
        "_record_type",
        "_source_url",
        "_crawled_at",
        "_bot",
        "_method",
        "_confidence",
        "_job_id",
    ]
    assert len(body) == 4
    assert (
        body[0]["title"],
        body[0]["salary"],
        body[0]["place.city"],
        body[0]["place.geo.lat"],
        body[0]["remote"],
    ) == ("Ingenieur für Straßenbau", "52000", "Köln", "50.9", "true")
    assert json.loads(body[0]["tags"]) == ["a", "b"] and body[0]["note"] == DATA[0]["note"]
    assert (body[1]["salary"], body[1]["note"]) == ("-5", "-12.5")  # negative numbers stay as they are
    assert (
        body[1]["title"].startswith("'=HYPERLINK")
        and body[2]["title"] == "'@SUM(1)"
        and body[2]["extra field"] == "'+1 555 0100"
    )
    assert body[2]["salary"] == ""


async def test_xlsx(anna: Account, job):
    book = load_workbook(io.BytesIO(await download(anna, job, "xlsx", include_metadata=False)))
    rows = list(book["Records"].iter_rows())
    heading = [cell.value for cell in rows[0]]
    body = [dict(zip(heading, row, strict=True)) for row in rows[1:]]
    assert len(body) == 4 and book["Records"].freeze_panes == "A2"
    assert (
        body[0]["salary"].value,
        body[0]["rate"].value,
        body[0]["remote"].value,
        body[0]["place.city"].value,
    ) == (52000, 12.5, True, "Köln")
    formula = body[1]["title"]
    assert (formula.data_type, formula.value, formula.quotePrefix) == ("s", DATA[1]["title"], True)
    assert body[1]["salary"].value == -5 and not body[1]["note"].quotePrefix
    assert not any(cell.data_type == "f" for row in rows for cell in row)


async def test_xlsx_starts_another_sheet_when_one_is_full(anna: Account, job, monkeypatch):
    monkeypatch.setattr(writers.XlsxWriter, "SHEET_ROWS", 3)
    book = load_workbook(
        io.BytesIO(await download(anna, job, "xlsx", fields=["title"], include_metadata=False))
    )
    assert book.sheetnames == ["Records", "Records 2"]
    titles = [[row[0] for row in sheet.iter_rows(values_only=True)] for sheet in book]
    assert titles == [
        ["title", DATA[0]["title"], DATA[1]["title"]],
        ["title", DATA[2]["title"], DATA[3]["title"]],
    ]


async def test_sqlite(anna: Account, job, tmp_path: Path):
    path = tmp_path / "export.sqlite"
    path.write_bytes(await download(anna, job, "sqlite"))
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    rows = db.execute("select * from records").fetchall()
    assert [row["title"] for row in rows] == [item["title"] for item in DATA]
    assert (
        rows[0]["salary"],
        rows[0]["rate"],
        rows[0]["remote"],
        rows[0]["place_city"],
        json.loads(rows[0]["tags"]),
    ) == (52000, 12.5, 1, "Köln", ["a", "b"])
    assert rows[2]["extra_field"] == "+1 555 0100" and rows[0]["_crawled_at"] == CRAWLED.isoformat()
    types = {row["name"]: row["type"] for row in db.execute("pragma table_info(records)")}
    assert (types["salary"], types["rate"], types["title"]) == ("INTEGER", "REAL", "TEXT")
    db.close()


@pytest.fixture
def warehouse(database):
    """A separate schema of the test database to load exports into. Every export makes a table with a name of its own."""
    url = make_url(database).set(drivername="postgresql")
    with psycopg.connect(url.render_as_string(hide_password=False), autocommit=True) as connection:
        connection.execute("create schema if not exists export_test")
    return url.set(query={"options": "-csearch_path=export_test"}).render_as_string(hide_password=False)


def check_table(url: str, table: str) -> None:
    with psycopg.connect(url, row_factory=dict_row) as connection:
        rows = connection.execute(SQL("select * from {}").format(Identifier(table))).fetchall()
        by_title = {row["title"]: row for row in rows}
        assert len(rows) == 4 and set(by_title) == {item["title"] for item in DATA}
        first, last = by_title[DATA[0]["title"]], by_title[DATA[3]["title"]]
        assert (
            first["salary"],
            float(first["rate"]),
            first["remote"],
            first["place_city"],
            first["tags"],
        ) == (52000, 12.5, True, "Köln", ["a", "b"])
        assert (
            first["note"] == DATA[0]["note"]
            and last["note"] == DATA[3]["note"]
            and first["_crawled_at"] == CRAWLED
        )
        query = "select column_name, data_type from information_schema.columns where table_name = %s"
        types = {row["column_name"]: row["data_type"] for row in connection.execute(query, (table,))}
        assert (types["salary"], types["rate"], types["remote"], types["tags"], types["_crawled_at"]) == (
            "bigint",
            "numeric",
            "boolean",
            "jsonb",
            "timestamp with time zone",
        )


async def test_postgres_script_loads_with_psql(anna: Account, job, warehouse, tmp_path: Path):
    finished = await export(anna, job, "postgres")
    script = tmp_path / "export.sql"
    script.write_bytes((await anna.client.get(f"/exports/{finished['id']}/download")).content)

    def load() -> subprocess.CompletedProcess[str]:
        command = ["psql", warehouse, "-X", "-q", "-f", str(script)]
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=tmp_path,
            env=os.environ | {"PGCLIENTENCODING": "LATIN1"},
        )

    loaded = load()
    assert loaded.returncode == 0 and not loaded.stderr, loaded.stderr
    table = f"openings_k_ln_2026_{uuid.UUID(finished['id']).hex[:8]}"
    check_table(warehouse, table)
    # A second load fails because the table is there. Scraped text must not run as commands then.
    assert "already exists" in load().stderr
    assert not (tmp_path / "omni_was_here").exists()
    check_table(warehouse, table)


async def test_postgres_table(anna: Account, job, warehouse, monkeypatch):
    formats = {item["format"]: item for item in await anna.ok("GET", "/export-formats")}
    assert (
        formats["postgres_table"]["available"] is False
        and "OMNI_EXPORT_POSTGRES_URL" in formats["postgres_table"]["note"]
    )
    assert all(
        formats[name]["available"] and formats[name]["extension"]
        for name in ("csv", "json", "jsonl", "xlsx", "sqlite", "postgres")
    )
    request = {"job_id": str(job.id), "format": "postgres_table"}
    assert "OMNI_EXPORT_POSTGRES_URL" in await anna.error("POST", "/exports", 409, json=request)

    monkeypatch.setattr(
        get_settings(),
        "export_postgres_url",
        SecretStr(warehouse.replace("postgresql://", "postgresql+psycopg://")),
    )
    assert {item["format"]: item["available"] for item in await anna.ok("GET", "/export-formats")}[
        "postgres_table"
    ] is True
    finished = await export(anna, job, "postgres_table")
    assert finished["record_count"] == 4 and finished["file_name"] is None and finished["file_size"] is None
    table = finished["options"]["table"]
    check_table(warehouse, table)
    assert table in await anna.error("GET", f"/exports/{finished['id']}/download", 409)

    monkeypatch.setattr(
        get_settings(), "export_postgres_url", SecretStr("postgresql://someone:hunter2@127.0.0.1:1/none")
    )
    failed = await export(anna, job, "postgres_table", status="failed")
    assert "could not be reached" in failed["error"] and "hunter2" not in failed["error"]


async def test_choosing_records_fields_and_bots(db, anna: Account, ben: Account, job):
    listing = {"job_id": str(job.id), "status": "valid", "sort": "created_at", "order": "asc"}
    items = (await anna.ok("GET", "/records", params=listing))["items"]
    ids = [item["id"] for item in items]

    async def titles(**options: Any) -> list[Any]:
        return [
            record.get("title")
            for record in json.loads(await download(anna, job, "json", include_metadata=False, **options))
        ]

    assert await titles(record_ids=ids[1:3]) == [DATA[1]["title"], DATA[2]["title"]]
    assert await titles(bot_ids=[items[0]["bot_id"]], search="köln") == [DATA[0]["title"]]
    assert await titles(statuses=["duplicate"]) == ["A duplicate"]
    assert len(await titles(statuses=[])) == 5
    assert await titles(filters=[{"field": "salary", "op": "gt", "value": "0"}]) == [DATA[0]["title"]]
    assert await titles(record_types=["article"]) == []
    chosen = json.loads(
        await download(
            anna, job, "json", include_metadata=False, fields=["place", "title"], record_ids=ids[:1]
        )
    )
    assert chosen == [{"place": DATA[0]["place"], "title": DATA[0]["title"]}]
    text = (
        await download(anna, job, "csv", include_metadata=False, fields=["place", "nothing", "title"])
    ).decode()
    assert next(csv.reader(io.StringIO(text))) == ["place.city", "place.geo.lat", "nothing", "title"]

    other = await add_job(db, anna.user)
    [elsewhere] = await add_records(db, other, {"title": "x"})
    bot = await add_bot(db, other)
    request = {"job_id": str(job.id), "format": "csv"}
    await anna.error(
        "POST", "/exports", 404, json=request | {"options": {"record_ids": [ids[0], str(elsewhere.id)]}}
    )
    await anna.error("POST", "/exports", 404, json=request | {"options": {"bot_ids": [str(bot.id)]}})
    await ben.error("POST", "/exports", 404, json=request)
    await anna.error("POST", "/exports", 422, json=request | {"format": "pdf"})
    unfinished = {"filters": [{"field": "salary", "op": "gt"}]}
    assert "Enter a value" in await anna.error(
        "POST", "/exports", 422, json=request | {"options": unfinished}
    )


@pytest.mark.parametrize("format", ["csv", "json", "jsonl", "xlsx", "sqlite", "postgres"])
async def test_empty_exports_are_valid_files(anna: Account, job, format, tmp_path: Path):
    content = await download(anna, job, format, record_types=["nothing"], include_metadata=False)
    if format == "json":
        assert json.loads(content) == []
    elif format == "sqlite":
        (tmp_path / "x").write_bytes(content)
        assert sqlite3.connect(tmp_path / "x").execute("select count(*) from records").fetchone() == (0,)
    elif format == "xlsx":
        assert load_workbook(io.BytesIO(content)).sheetnames == ["Records"]


async def test_lifecycle(db, redis, anna: Account, ben: Account, job):
    created = await anna.ok("POST", "/exports", 201, json={"job_id": str(job.id), "format": "csv"})
    path = f"/exports/{created['id']}"
    assert await redis.llen("omni:queue:exports") == 1
    assert "not ready" in await anna.error("GET", f"{path}/download", 409)
    async with redis.pubsub() as listener:
        await listener.subscribe(channel_for(anna.user.id))
        assert (await listener.get_message(timeout=2))["type"] == "subscribe"
        await run_export(uuid.UUID(created["id"]))
        events = []
        while message := await listener.get_message(timeout=0.3):
            events.append(orjson.loads(message["data"]))
    assert [(event["type"], event["data"]["status"]) for event in events] == [
        ("export.updated", "running"),
        ("export.updated", "completed"),
    ]
    assert events[-1]["data"]["record_count"] == 4 and events[-1]["data"]["job_name"] == job.name
    await run_export(uuid.UUID(created["id"]))  # delivered twice: nothing happens
    for method, route in (("GET", f"{path}/download"), ("DELETE", path)):
        await ben.error(method, route, 404)
    assert (await ben.ok("GET", "/exports"))["total"] == 0
    await ben.error("GET", "/exports", 404, params={"job_id": str(job.id)})

    row = await db.get(ExportJob, uuid.UUID(created["id"]), populate_existing=True)
    file = BlobStore().path_for(row.file_key)
    assert file.is_file() and list(file.parent.glob(".tmp-*")) == []
    away = file.rename(file.with_suffix(".away"))
    assert "Create the export again" in await anna.error("GET", f"{path}/download", 404)
    away.rename(file)
    await anna.ok("DELETE", path, 204)
    assert not file.exists()
    await run_export(uuid.UUID(created["id"]))  # deleted: nothing to do
    actions = {entry["action"] for entry in (await anna.ok("GET", "/audit-logs"))["items"]}
    assert {"export.created", "export.deleted"} <= actions


async def test_a_failure_is_explained_and_leaves_no_files(anna: Account, job, monkeypatch):
    def broken(self: Any, rows: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(writers.CsvWriter, "write", broken)
    failed = await export(anna, job, "csv", status="failed")
    assert "disk space" in failed["error"] and failed["finished_at"]
    assert "failed" in await anna.error("GET", f"/exports/{failed['id']}/download", 409)
    folder = BlobStore().path_for("exports/x").parent
    assert list(folder.glob(f"*{uuid.UUID(failed['id']).hex}*")) == []


async def test_deleted_while_running(anna: Account, job, monkeypatch):
    created = await anna.ok("POST", "/exports", 201, json={"job_id": str(job.id), "format": "json"})
    real = runner._write

    async def delete_first(export: Any, job: Any) -> Any:
        await anna.ok("DELETE", f"/exports/{created['id']}", 204)
        return await real(export, job)

    monkeypatch.setattr(runner, "_write", delete_first)
    await run_export(uuid.UUID(created["id"]))
    assert not BlobStore().path_for(f"exports/{uuid.UUID(created['id']).hex}.json").exists()
    await anna.error("GET", f"/exports/{MISSING}/download", 404)


async def test_large_selections(db, anna: Account, job):
    records = await add_records(db, job, *({"title": f"Row {n}"} for n in range(300)), record_type="bulk")
    ids = [str(record.id) for record in records]
    finished = await export(anna, job, "jsonl", record_ids=ids, record_types=["bulk"], fields=["title"])
    assert finished["record_count"] == 300
    assert finished["options"]["record_ids"] == ids[:100] and finished["options"]["record_id_count"] == 300
    request = {"job_id": str(job.id), "format": "csv"}
    many = [str(uuid.uuid4()) for _ in range(70_000)]
    await anna.error("POST", "/exports", 404, json=request | {"options": {"bot_ids": many}})
    await anna.error("POST", "/exports", 422, json=request | {"options": {"record_ids": many}})
    await anna.error(
        "POST", "/exports", 422, json=request | {"options": {"fields": [f"f{n}" for n in range(501)]}}
    )


async def test_large_exports_are_complete(db, anna: Account, job):
    await add_records(
        db, job, *({"title": f"Row {n}", "group": n % 7} for n in range(2500)), record_type="bulk"
    )
    lines = (await download(anna, job, "jsonl", record_types=["bulk"])).decode().splitlines()
    assert len(lines) == 2500 and {json.loads(line)["title"] for line in lines} == {
        f"Row {n}" for n in range(2500)
    }
