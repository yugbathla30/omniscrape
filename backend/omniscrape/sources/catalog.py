from __future__ import annotations

from omniscrape.net.urls import host_of
from omniscrape.sources.finance import FINANCE, REVIEWED
from omniscrape.sources.models import Source

__all__ = ["REVIEWED", "SOURCES", "source_for"]

SOURCES: dict[str, Source] = {source.id: source for source in FINANCE}


def source_for(url: str) -> Source | None:
    """The catalog entry for an address, most specific domain first."""
    host = host_of(url).removeprefix("www.")
    matches = [
        (len(domain), source)
        for source in SOURCES.values()
        for domain in source.domains
        if host == domain or host.endswith(f".{domain}")
    ]
    return max(matches, key=lambda match: match[0])[1] if matches else None
