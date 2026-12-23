"""Checks that a value a model returned is really on the page. Values that aren't are dropped by the caller."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import urldefrag, urljoin, urlsplit

from omniscrape.enums import FieldType

_WORD = re.compile(r"\w+", re.UNICODE)
_NUMBER = re.compile(r"\d[\d.,\u00a0\u202f' ]*\d|\d")
_LINK = re.compile(r"<((?:https?:|mailto:|tel:)[^\s<>]+)>|\]\((https?:[^\s)]+)\)")
_ISO_DATE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})")
_MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
_SHINGLE = 3


def _words(text: str) -> list[str]:
    return _WORD.findall(unicodedata.normalize("NFKC", text).casefold())


def _digits(text: str) -> set[str]:
    """Numbers without separators, so "50,000" and "50 000" are the same. Also the part before a decimal point."""
    found = set()
    for match in _NUMBER.findall(text):
        found.add(re.sub(r"\D", "", match))
        whole = re.sub(r"[.,]\d{1,2}$", "", match)
        found.add(re.sub(r"\D", "", whole))
        found.update(re.findall(r"\d+", match))
    return {number.lstrip("0") or "0" for number in found}


def _same_url(url: str) -> str:
    return urldefrag(url)[0].rstrip("/").casefold()


class PageEvidence:
    """What one piece of `page_text` output can prove."""

    def __init__(self, text: str, base_url: str):
        self._base = base_url
        self._urls = {_same_url(a or b): (a or b) for a, b in _LINK.findall(text)}
        visible = _LINK.sub(" ", text)
        words = _words(visible)
        self._joined = f" {' '.join(words)} "
        self._shingles = {tuple(words[i : i + _SHINGLE]) for i in range(len(words) - _SHINGLE + 1)}
        self._numbers = _digits(visible)
        self._wordset = set(words)

    def ground(self, value: str, kind: FieldType) -> str | None:
        """The value when the page supports it (addresses come back absolute), otherwise None."""
        value = value.strip()
        if not value:
            return None
        if kind in (FieldType.URL, FieldType.IMAGE):
            return self._url(value)
        if kind is FieldType.EMAIL:
            value = value.removeprefix("mailto:")
            return value if self._has(value) or f"mailto:{value.casefold()}" in self._urls else None
        if self._has(value):
            return value
        if kind in (FieldType.NUMBER, FieldType.CURRENCY, FieldType.PHONE):
            numbers = {re.sub(r"\D", "", n).lstrip("0") or "0" for n in re.findall(r"\d[\d,.]*", value)}
            return (
                value
                if numbers
                and all(n in self._numbers or n.removesuffix("00") in self._numbers for n in numbers)
                else None
            )
        if kind is FieldType.DATE:
            return value if self._date(value) else None
        return value if self._mostly_quoted(value) else None

    def _has(self, value: str) -> bool:
        words = _words(value)
        return bool(words) and f" {' '.join(words)} " in self._joined

    def _url(self, value: str) -> str | None:
        try:
            absolute = urljoin(self._base, value.strip("<>"))
            scheme = urlsplit(absolute).scheme
        except ValueError:
            return None
        if scheme not in ("http", "https"):
            return None
        if known := self._urls.get(_same_url(absolute)):
            return known
        return absolute if "." in value and "://" in value and self._has(value) else None

    def _date(self, value: str) -> bool:
        """Accepts "2026-03-05" when the page says "5 March 2026" in some order."""
        if not (match := _ISO_DATE.match(value)):
            return False
        year, month, day = (int(part) for part in match.groups())
        if not 1 <= month <= 12:
            return False
        month_seen = str(month) in self._numbers or any(
            len(w) >= 3 and _MONTHS[month - 1].startswith(w) for w in self._wordset
        )
        return month_seen and str(day) in self._numbers and bool({str(year), str(year % 100)} & self._numbers)

    def _mostly_quoted(self, value: str) -> bool:
        """Long text may skip a caption or a line break. Short text has to match exactly."""
        words = _words(value)
        if len(words) < 8:
            return False
        shingles = [tuple(words[i : i + _SHINGLE]) for i in range(len(words) - _SHINGLE + 1)]
        return sum(s in self._shingles for s in shingles) / len(shingles) >= 0.8
