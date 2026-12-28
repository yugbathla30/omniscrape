"""JSON for whatever a page contained, read and written with Python's own json module.

Websites decide what passes through here, so it has to be memory-safe, and one odd value must not cost the rest of a document: NaN and
numbers too large for a float become null, and half of a surrogate pair becomes a replacement character.
"""

from __future__ import annotations

import json
import math
import re
from datetime import date, time
from enum import Enum
from typing import Any

MAX_NESTING = 500  # far more than real documents have, and safe for every function that walks through one
MAX_DIGITS = 4300  # Python refuses to convert longer whole numbers

_NUL = re.compile(rb"(\\\\)|\\u0000")  # an escaped backslash comes first: what follows it is ordinary text
_SURROGATES = re.compile(
    r"\\\\"
    r"|\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}"  # a whole pair
    r"|(\\u[dD][89a-fA-F][0-9a-fA-F]{2})"  # half of one
)


def loads(source: str | bytes) -> Any:
    """Raises ValueError when it is not JSON, or nested without end."""
    data = source.encode("utf-8", "replace") if isinstance(source, str) else source
    text = data.decode("utf-8", "replace")
    if "\\ud" in text or "\\uD" in text:
        text = _SURROGATES.sub(lambda match: "\\ufffd" if match[1] else match[0], text)
    try:
        value = _read(text)
    except RecursionError:
        raise ValueError("The JSON is nested too deeply") from None
    if text.count("[") + text.count("{") > MAX_NESTING and not _is_shallow(value):
        raise ValueError("The JSON is nested too deeply")
    return value


def dumps(value: Any, *, sort_keys: bool = False) -> bytes:
    """Compact and always valid. What JSON has no form for is written as text."""
    encoder = _SORTED if sort_keys else _COMPACT
    try:
        text = encoder.encode(value)
    except (TypeError, ValueError):  # NaN, infinity, or a key such as a date
        text = encoder.encode(_repaired(value))
    return text.encode("utf-8", "replace")


def plain(value: Any) -> Any:
    """The value as PostgreSQL's jsonb accepts it: only JSON types, and no NUL characters."""
    return loads(_NUL.sub(rb"\1", dumps(value)))


def _read(text: str) -> Any:
    try:
        return _DECODER.decode(text)
    except json.JSONDecodeError:
        raise
    except ValueError:  # a whole number with thousands of digits
        return _PATIENT_DECODER.decode(text)


def _is_shallow(value: Any) -> bool:
    level = [value]
    for _ in range(MAX_NESTING):
        level = [
            child
            for parent in level
            for child in (parent.values() if isinstance(parent, dict) else parent)
            if isinstance(child, (dict, list))
        ]
        if not level:
            return True
    return False


def _float(text: str) -> float | None:
    number = float(text)
    return number if math.isfinite(number) else None


def _int(text: str) -> int | None:
    return int(text) if len(text) <= MAX_DIGITS else None


def _null(_name: str) -> None:
    """NaN, Infinity and -Infinity, which many servers write although JSON has no such values."""


def _as_text(value: Any) -> Any:
    if isinstance(value, (date, time)):
        return value.isoformat()
    return value.value if isinstance(value, Enum) else str(value)


def _repaired(value: Any) -> Any:
    if isinstance(value, dict):
        return {_key(key): _repaired(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_repaired(item) for item in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


def _key(key: Any) -> str:
    return key if isinstance(key, str) else json.dumps(key, default=_as_text).strip('"')


_DECODER = json.JSONDecoder(parse_float=_float, parse_constant=_null)
_PATIENT_DECODER = json.JSONDecoder(parse_float=_float, parse_constant=_null, parse_int=_int)
_COMPACT = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"), default=_as_text)
_SORTED = json.JSONEncoder(
    ensure_ascii=False, allow_nan=False, separators=(",", ":"), default=_as_text, sort_keys=True
)
