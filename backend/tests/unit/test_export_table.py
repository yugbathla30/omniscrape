from __future__ import annotations

import csv
from pathlib import Path

import pytest
from openpyxl import load_workbook

from omniscrape.contracts import SchemaSpec
from omniscrape.export import table, writers
from omniscrape.export.table import (
    METADATA,
    OVERFLOW,
    Column,
    RowBuilder,
    Survey,
    dump_json,
    flatten,
    plan_columns,
    slug,
    sql_names,
)


def planned(
    *records: dict, schema: SchemaSpec | None = None, fields: list[str] | None = None, metadata: bool = False
) -> list[Column]:
    survey = Survey()
    for record in records:
        survey.add(record)
    return plan_columns(survey, schema, fields or [], metadata)


def rows(*records: dict, **options) -> list[list]:
    columns = planned(*records, **options)
    builder = RowBuilder(columns, options.get("fields") or [], False)
    return [builder.row(record, {}) for record in records]


def test_flatten():
    assert flatten({"a": {"b": 1, "c": {"d": [1, 2]}}, "e": {}, "f": None}) == {
        "a.b": 1,
        "a.c.d": [1, 2],
        "e": {},
        "f": None,
    }
    assert flatten({"a.b": 1, "a": {"b": 2}}) == {"a.b": 1, "a.b_2": 2}
    deep: dict = {"x": 1}
    for _ in range(300):
        deep = {"x": deep}
    assert len(flatten(deep)) == 1


def test_column_types():
    records = [
        {"i": 1, "n": 1, "b": True, "t": "x", "j": [1], "mixed": 1, "none": None, "big": 2**70},
        {"i": 2, "n": 1.5, "b": False, "t": "y", "j": [], "mixed": "a", "none": None},
    ]
    assert {column.key: column.type for column in planned(*records)} == {
        "i": "integer", "n": "number", "b": "boolean", "t": "text", "j": "json", "mixed": "text", "none": "text", "big": "number",
    }  # fmt: skip
    assert rows({"m": 1}, {"m": True}, {"m": [1]}, {"m": "x"}) == [["1"], ["true"], ["[1]"], ["x"]]
    assert rows({"n": float("inf")}, {"n": 1.5}) == [[None], [1.5]]


def test_column_order_and_metadata():
    schema = SchemaSpec.model_validate({"fields": [{"name": "title"}, {"name": "place"}]})
    records = [
        {"rare": 1, "place": {"zip": 1, "city": "x"}, "title": "a", "common": 1},
        {"common": 2, "title": "b"},
    ]
    assert [column.name for column in planned(*records, schema=schema, metadata=True)] == [
        "title",
        "place.city",
        "place.zip",
        "common",
        "rare",
        *METADATA,
    ]
    assert [column.name for column in planned(*records, fields=["common", "place", "gone"])] == [
        "common",
        "place.city",
        "place.zip",
        "gone",
    ]
    clash = planned({"_record_id": "mine", OVERFLOW: 1}, metadata=True)
    assert [column.name for column in clash][:2] == [f"{OVERFLOW}_2", "_record_id_2"] and len(
        {column.name for column in clash}
    ) == len(clash)


def test_too_many_keys_share_one_column(monkeypatch):
    monkeypatch.setattr(table, "MAX_COLUMNS", 2)
    monkeypatch.setattr(table, "MAX_TRACKED_KEYS", 3)
    records = [{"a": 1, "b": 1, "c": 1, "d": 1}, {"a": 2, "b": 2}, {"z": {"y": 5}}]
    columns = planned(*records)
    assert [column.name for column in columns] == ["a", "b", OVERFLOW]
    assert rows(*records) == [[1, 1, '{"c":1,"d":1}'], [2, 2, None], [None, None, '{"z.y":5}']]


def test_chosen_fields_are_found_even_when_there_are_too_many_keys(monkeypatch):
    monkeypatch.setattr(table, "MAX_TRACKED_KEYS", 1)
    assert rows({"a": 1, "b": {"c": 2}, "d": 3}, fields=["a", "b"]) == [[1, None, '{"b.c":2}']]


def test_json_has_no_infinity():
    assert dump_json({"a": [float("inf"), 1.5], "é": 2**70}) == '{"a":[null,1.5],"é":1180591620717411303424}'


def test_sql_names_are_safe_and_unique():
    names = sql_names(
        [
            "Job Title",
            "job_title",
            "JOB-TITLE",
            'x"; drop table y; --',
            "価格",
            "!!!",
            "ctid",
            "_record_id",
            "a" * 80,
            "a" * 90,
            "é" * 40,
        ]
    )
    assert names[:8] == [
        "job_title",
        "job_title_2",
        "job_title_3",
        "x_drop_table_y",
        "価格",
        "field",
        "ctid_2",
        "_record_id",
    ]
    assert all(len(name.encode()) <= 63 for name in names) and len(set(names)) == len(names)


def test_slug():
    assert slug("Köln: Jobs / 2026\r\n") == "k-ln-jobs-2026"
    assert slug("求人") == "records" and slug("../../etc") == "etc"


@pytest.mark.parametrize(
    "text",
    [
        "=1+1",
        "+cmd|' /C calc'!A0",
        "-2+3",
        "@SUM(A1)",
        "  =1",
        "\t=1",
        "\rx",
        "＝1+1",
        "-",
        "+1-2",
        "-1,2=3",
        "+1 555 0100",
        "\n=1",
        "-A1",
    ],
)
def test_formulas_are_recognized(text):
    assert writers.starts_formula(text)
    assert writers.CsvWriter._cell(text) == f"'{text}"


@pytest.mark.parametrize(
    "value",
    [
        "-5",
        "-12.5",
        "+3",
        "-1,234.50",
        "-7%",
        "-1e-5",
        "-.5",
        "",
        "a=1",
        "2026-01-01",
        "x-ray",
        -5,
        -1.5,
        0,
        None,
    ],
)
def test_numbers_and_plain_text_stay(value):
    assert writers.CsvWriter._cell(value) == value


def test_headings_can_hold_formulas_too(tmp_path: Path):
    columns = [Column("=1+1", "=1+1", "text")]
    writer = writers.CsvWriter(tmp_path / "x.csv", columns, "t")
    writer.close()
    assert next(csv.reader((tmp_path / "x.csv").open())) == ["'=1+1"]


def test_xlsx_limits(tmp_path: Path):
    columns = [Column("a", "a", "text"), Column("b", "b", "integer")]
    writer = writers.XlsxWriter(tmp_path / "x.xlsx", columns, "t")
    writer.write([["y" * 40_000, 12345678901234567], ["bell\x07", 5]])
    writer.close()
    _, long, control = load_workbook(tmp_path / "x.xlsx")["Records"].iter_rows(values_only=True)
    assert (
        len(long[0]) == 32_767 and long[0].endswith("32,767 characters]") and long[1] == "12345678901234567"
    )
    assert control == ("bell", 5)
