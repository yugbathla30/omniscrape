"""Reading JSON out of model answers and checking it against a schema."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from omniscrape.llm.jsontools import InvalidAnswer, conform, is_strict, parse_json

ITEMS = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}, "price": {"type": ["string", "null"]}}, "required": ["name", "price"], "additionalProperties": False}}},
    "required": ["items"],
    "additionalProperties": False,
}  # fmt: skip
GOOD = '{"items": [{"name": "Lamp", "price": "9 EUR"}]}'


@pytest.mark.parametrize(
    "text",
    [
        GOOD,
        f"```json\n{GOOD}\n```",
        f"```\n{GOOD}```",
        f"Sure! Here is the JSON you asked for:\n\n{GOOD}\n\nLet me know if you need more.",
        f'<think>The schema wants {{"items": []}} I guess</think>\n{GOOD}',
        f'I first thought of {{"other": 1}} but this is right: {GOOD}',
        '[{"name": "Lamp", "price": "9 EUR"}]',  # the bare list
        '{"items": [{"name": "Lamp", "price": "9 EUR", "color": "red"}], "note": "extra keys are dropped"}',
    ],
)
def test_finds_the_object_around_other_text(text: str):
    assert parse_json(text, ITEMS) == {"items": [{"name": "Lamp", "price": "9 EUR"}]}


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("", "empty"),
        ("I can't help with that.", "no complete JSON object"),
        ('{"items": [{"name": "Lamp", "pri', "no complete JSON object"),
        ('{"things": []}', "answer.items is missing"),
        ('{"items": [{"name": null, "price": null}]}', "answer.items[0].name must be string, not null"),
        ('{"items": "Lamp"}', "answer.items[0] must be object, not string"),
        ('{"items": [{"name": NaN, "price": null}]}', "no complete JSON object"),
    ],
)
def test_says_what_is_wrong(text: str, problem: str):
    with pytest.raises(InvalidAnswer) as error:
        parse_json(text, ITEMS)
    assert problem in str(error.value)


def test_lossless_differences_are_fixed_instead_of_reported():
    value, errors = conform({"items": [{"name": 42}]}, ITEMS)
    assert errors == []
    assert value == {"items": [{"name": "42", "price": None}]}


def test_enum_ignores_case_and_spacing():
    schema = {"type": "string", "enum": ["job_opening", "list"]}
    assert conform("Job Opening", schema) == ("job_opening", [])
    assert conform("other", schema)[1] == ["answer must be one of job_opening, list"]


def test_limits_and_patterns():
    assert conform(["a", "b", "c"], {"type": "array", "maxItems": 2}) == (["a", "b"], [])
    assert conform([], {"type": "array", "minItems": 1})[1]
    assert conform(11, {"type": "integer", "minimum": 1, "maximum": 10})[1] == ["answer is above 10"]
    assert conform("abc", {"type": "string", "maxLength": 2})[1]
    assert conform("abc", {"type": "string", "pattern": "^x"})[1]


def test_schemas_generated_by_pydantic_work():
    class Point(BaseModel):
        x: int
        label: str | None = None

    class Line(BaseModel):
        points: list[Point]

    schema = Line.model_json_schema()
    assert parse_json('{"points": [{"x": "3"}]}', schema) == {"points": [{"x": 3}]}
    with pytest.raises(InvalidAnswer, match=r"points\[0\]\.x must be integer"):
        parse_json('{"points": [{"x": "three"}]}', schema)


def test_strict_schemas_are_recognized():
    assert is_strict(ITEMS)
    assert not is_strict(
        {
            "type": "object",
            "properties": {"a": {"type": "string"}},
            "required": [],
            "additionalProperties": False,
        }
    )
    assert not is_strict(
        {
            "type": "object",
            "properties": {"a": {"type": "object", "properties": {}}},
            "required": ["a"],
            "additionalProperties": False,
        }
    )
