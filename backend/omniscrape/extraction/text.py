"""Small text helpers shared by every extractor. All regular expressions here are linear."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from functools import lru_cache
from typing import Any
from urllib.parse import urljoin, urlsplit

MAX_TEXT = 200_000
MAX_VALUE = 20_000  # one field of one record

_CONTROL = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufeff\u200b\u200e\u200f\u2060\u00ad\ud800-\udfff\ue000-\uf8ff\U000f0000-\U0010fffd]"
)
_SPACE = re.compile(r"\s+")
_INLINE_SPACE = re.compile(r"[^\S\n]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_WORD = re.compile(r"[^\W_]+")
_NOT_PLURAL = frozenset(
    [
        "address",
        "status",
        "series",
        "news",
        "class",
        "business",
        "bus",
        "gas",
        "process",
        "access",
        "analysis",
        "basis",
        "canvas",
        "campus",
        "bonus",
        "focus",
        "ios",
        "aws",
        "always",
        "this",
        "is",
        "as",
        "us",
        "has",
        "was",
        "plus",
        "less",
        "across",
        "express",
        "press",
        "gps",
        "sms",
        "css",
        "js",
    ]
)
_BAD_SCHEMES = (
    "javascript:",
    "mailto:",
    "tel:",
    "data:",
    "blob:",
    "about:",
    "sms:",
    "file:",
    "ftp:",
    "whatsapp:",
)


def clean(value: Any, limit: int = MAX_VALUE) -> str:
    """One line of text: no control characters, no icon-font characters, single spaces."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    if text.isprintable() and "  " not in text:  # the usual case, and much faster
        return text.strip()[:limit]
    if len(text) > limit * 4:
        text = text[: limit * 4]
    return _SPACE.sub(" ", _CONTROL.sub("", text)).strip()[:limit]


def clean_block(value: Any, limit: int = MAX_TEXT) -> str:
    """Text that keeps its line breaks."""
    if value is None:
        return ""
    text = str(value)[: limit * 4]
    if text.isprintable() and "  " not in text:
        return text.strip()[:limit]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _INLINE_SPACE.sub(" ", _CONTROL.sub("", text))
    return _BLANK_LINES.sub("\n\n", "\n".join(line.strip() for line in text.split("\n"))).strip()[:limit]


def singular(word: str) -> str:
    """A rough English singular, good enough to compare field names with labels."""
    if len(word) < 4 or word in _NOT_PLURAL or word.endswith(("ss", "us", "is")):
        return word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("xes", "ches", "shes", "sses")):
        return word[:-2]
    return word[:-1] if word.endswith("s") else word


@lru_cache(maxsize=16384)
def tokens(text: str) -> tuple[str, ...]:
    """Lower-case singular words of a name, label, class or key: "hiringOrganization" -> ("hiring", "organization")."""
    text = _CAMEL.sub(" ", text[:200]).replace("%", " percent ")
    return tuple(singular(word.lower()) for word in _WORD.findall(text))


def absolute_url(url: Any, base: str) -> str | None:
    """Absolute http(s) address, or None when the value can't be opened."""
    if not isinstance(url, str):
        return None
    url = _SPACE.sub(" ", _CONTROL.sub("", url[:4096])).strip()
    if not url or url.startswith("#") or url.lower().startswith(_BAD_SCHEMES):
        return None
    try:
        joined = urljoin(base, url.replace(" ", "%20"))
        parts = urlsplit(joined)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        _ = parts.port  # raises on a bad port
    except ValueError:
        return None
    return joined


def scrub(
    value: Any, *, depth: int = 12, budget: list[int] | None = None, text: Callable[[str], str] | None = None
) -> Any:
    """Copy of a JSON value that is safe to store: bounded size and depth, no control characters, no NaN. `text` converts strings."""
    budget = [20_000] if budget is None else budget
    budget[0] -= 1
    if budget[0] < 0 or depth < 0:
        return None
    if isinstance(value, str):
        if value in ("null", "NULL"):  # the US Treasury and others write a missing value as text
            return None
        return text(value) if text else clean_block(value, MAX_VALUE)
    if isinstance(value, bool) or value is None or isinstance(value, int):
        return value if value is None or isinstance(value, bool) or abs(value) < 1 << 63 else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if budget[0] <= 0:
                break
            out[clean(key, 200)] = scrub(item, depth=depth - 1, budget=budget, text=text)
        return out
    if isinstance(value, (list, tuple)):
        items = []
        for item in value:
            if budget[0] <= 0:
                break
            items.append(scrub(item, depth=depth - 1, budget=budget, text=text))
        return items
    return clean(value)


def unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))


def shorten(text: str, limit: int = 80) -> str:
    text = clean(text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
