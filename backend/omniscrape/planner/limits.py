"""Crawl settings that people put into their sentence: "crawl up to 500 pages and export the results as CSV"."""

from __future__ import annotations

import re
from typing import Any

from omniscrape.config import get_settings
from omniscrape.planner.parser import parse_instruction

_NUMBER = r"(\d{1,3}(?:[,. ]\d{3})+|\d+)(\s?k\b)?"
# "The first 3 pages" means pages of a list, not all pages of a crawl, so it isn't here.
_AT_MOST = r"(?:up to|at most|no more than|not more than|max\.?|maximum|maximum of|max of|limit(?:ed)? (?:it |the crawl )?to|limit of|stop after|within)"
_PAGES = re.compile(
    rf"\b{_AT_MOST}\s+(?:about\s+|around\s+|a total of\s+)?{_NUMBER}\s+(?:web\s?)?pages?\b(?!\s+of\s+(?!results))|\b(?:crawl|visit|read|scan|check)\s+{_NUMBER}\s+pages?\b|\b{_NUMBER}\s+pages?\s+(?:max(?:imum)?|at most|limit)\b",
    re.I,
)
_DEPTH = re.compile(
    r"\b(?:crawl |link |max(?:imum)? )?depth\s*(?:of|is|=|:)?\s*(\d{1,2})\b|\b(\d{1,2})\s+(?:levels?|links?|clicks?)\s+deep\b",
    re.I,
)


def settings_in(instruction: str) -> dict[str, Any]:
    """Settings of JobConfig that the sentence names. The caller applies those that nobody has set explicitly."""
    found: dict[str, Any] = {}
    if match := _PAGES.search(instruction):
        digits, thousands = next(
            pair for pair in zip(match.groups()[::2], match.groups()[1::2], strict=True) if pair[0]
        )
        pages = int(re.sub(r"\D", "", digits)) * (1000 if thousands else 1)
        if 1 <= pages <= 1_000_000:
            found["max_pages"] = pages
    if match := _DEPTH.search(instruction):
        depth = int(match.group(1) or match.group(2))
        if depth <= 50:
            found["max_depth"] = depth
    output = parse_instruction(instruction).output_format if instruction.strip() else None
    if output == "postgres" and get_settings().export_postgres_url.get_secret_value():
        output = "postgres_table"  # straight into the database instead of an .sql file
    if output:
        found["output_format"], found["export_on_finish"] = output, True
    return found
