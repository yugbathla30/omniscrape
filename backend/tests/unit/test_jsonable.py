import json
import math
from datetime import UTC, date, datetime
from enum import Enum

import pytest

from omniscrape.extraction.apis import parse_api
from omniscrape.extraction.validate import fingerprint
from omniscrape.jsonable import MAX_NESTING, dumps, loads, plain

SUPPLY = 420_690_000_000_000_000_000_123


def test_every_digit_of_a_large_number_survives():
    assert json.loads(dumps({"b": SUPPLY, "a": 1}, sort_keys=True)) == {"a": 1, "b": SUPPLY}
    assert plain({"supply": SUPPLY, "name": "Pepe\x00"}) == {"supply": SUPPLY, "name": "Pepe"}
    assert plain({"id": 9_223_372_036_854_775_808}) == {"id": 9_223_372_036_854_775_808}


def test_records_with_large_numbers_have_a_fingerprint():
    seen = {fingerprint("coin", {"supply": value}) for value in (SUPPLY, SUPPLY + 1, 4.2069e23, 1.0)}
    assert len(seen) == 4
    assert fingerprint("coin", {"supply": 4.2069e23}) == fingerprint("coin", {"supply": 4.2069e23})


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ('{"a": NaN, "b": 1}', {"a": None, "b": 1}),
        ("[Infinity, -Infinity, 2.5]", [None, None, 2.5]),
        ('{"a": 1e999, "b": 1}', {"a": None, "b": 1}),
        ('{"a": ' + "9" * 5000 + ', "b": 1}', {"a": None, "b": 1}),
        (r'{"a": "half \ud83d", "b": "\ude00 half"}', {"a": "half \ufffd", "b": "\ufffd half"}),
        (r'{"a": "\ud83d\ude00", "b": "\\ud83d"}', {"a": "\U0001f600", "b": r"\ud83d"}),
        ('{"a": "raw \ud83d"}', {"a": "raw ?"}),
        (b'{"a": "bad \xff byte"}', {"a": "bad \ufffd byte"}),
        ('{"a": 1, "a": 2}', {"a": 2}),
        (' \n{"a": 0.1}\t', {"a": 0.1}),
    ],
)
def test_one_odd_value_does_not_cost_the_document(written, read):
    assert loads(written) == read


@pytest.mark.parametrize(
    "text", ["", "nonsense", "{} {}", "[01]", "[1.]", "{'a': 1}", '{"a": undefined}', '["a\tb"]', "[1,]", "\ufeff{}"]
)  # fmt: skip
def test_what_is_not_json_is_refused(text):
    with pytest.raises(ValueError):
        loads(text)


@pytest.mark.parametrize("depth", [MAX_NESTING + 1, 5000, 500_000])
@pytest.mark.parametrize(("start", "end"), [("[", "]"), ('{"a":', "}")])
def test_endless_nesting_is_refused(depth, start, end):
    with pytest.raises(ValueError, match="too deeply"):
        loads(start * depth + "1" + end * depth)
    with pytest.raises(ValueError):
        loads(start * depth)


def test_real_nesting_and_long_lists_are_read():
    assert loads("[" * MAX_NESTING + "]" * MAX_NESTING)
    assert len(loads("[" + ",".join(["[]", "{}"] * 5000) + "]")) == 10_000


class Colour(Enum):
    RED = "red"


def test_what_is_written_is_always_valid_json():
    written = dumps(
        {
            "nan": [math.nan, math.inf, 1.5],
            "day": date(2026, 1, 2),
            "moment": datetime(2026, 1, 2, 3, 4, tzinfo=UTC),
            "colour": Colour.RED,
            "half": "x\ud83d",
            "pair": (1, 2),
            date(2026, 1, 2): "a day as a key",
            None: 1,
        },
        sort_keys=True,
    )
    assert json.loads(written, parse_constant=pytest.fail) == {
        "2026-01-02": "a day as a key",
        "colour": "red",
        "day": "2026-01-02",
        "half": "x?",
        "moment": "2026-01-02T03:04:00+00:00",
        "nan": [None, None, 1.5],
        "null": 1,
        "pair": [1, 2],
    }


@pytest.mark.parametrize("text", [r"\u0000", r"C:\u0000\x", "\\\\\x00", "\x00", "\\"])
def test_text_about_escapes_is_kept(text):
    """A programming tutorial writes about NUL characters. That text used to break the page it was on."""
    assert plain({"description": text}) == {"description": text.replace("\x00", "")}


def test_an_api_answer_with_odd_values_keeps_its_rows():
    body = rb"""{"data": [
        {"symbol": "KEY", "price": 18.93, "change": NaN, "note": "\ud83d"},
        {"symbol": "KEYS", "price": 1e999, "change": -0.5, "note": "ok"}
    ]}"""
    payload = parse_api("https://api.example.com/quotes", "application/json", body, None)
    rows = [draft.data for draft in payload.records]
    assert [row["symbol"] for row in rows] == ["KEY", "KEYS"]
    assert [row.get("price") for row in rows] == [18.93, None]
    assert [row.get("change") for row in rows] == [None, -0.5]
    assert json.loads(dumps(rows)) == rows
