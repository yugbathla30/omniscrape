"""JSON for whatever a page contained.

orjson is fast and strict: it refuses whole numbers beyond 64 bits. Token supplies are often larger, so those go through the standard
library, which keeps every digit.
"""

from __future__ import annotations

import json
import re
from typing import Any

import orjson

_DIGITS = re.compile(rb"\d{19,}")


def dumps(value: Any, *, sort_keys: bool = False) -> bytes:
    options = orjson.OPT_NON_STR_KEYS | (orjson.OPT_SORT_KEYS if sort_keys else 0)
    try:
        return orjson.dumps(value, option=options, default=str)
    except TypeError:
        text = json.dumps(value, sort_keys=sort_keys, ensure_ascii=False, separators=(",", ":"), default=str)
        return text.encode("utf-8", "replace")


def plain(value: Any) -> Any:
    """The value as PostgreSQL's jsonb accepts it: only JSON types, and no NUL characters."""
    data = dumps(value).replace(b"\\u0000", b"")
    big = _DIGITS.search(data) is not None
    return json.loads(data) if big else orjson.loads(data)  # orjson would round a large number
