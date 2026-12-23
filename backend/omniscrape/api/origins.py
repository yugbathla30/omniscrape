"""Which websites may act for a signed-in browser."""

from __future__ import annotations

from urllib.parse import urlsplit

from starlette.datastructures import Headers

from omniscrape.config import get_settings


def configured_origins() -> list[str]:
    origins = [origin.rstrip("/").lower() for origin in get_settings().cors_origins]
    if "*" in origins:
        raise ValueError(
            "OMNI_CORS_ORIGINS can't be *. List the exact addresses, such as https://scrape.example.com."
        )
    return origins


def origin_allowed(headers: Headers) -> bool:
    """True for a configured origin, and for a page served from the same host as this API."""
    origin = headers.get("origin", "").lower()
    if origin in configured_origins():
        return True
    address = urlsplit(origin)
    # With secure cookies the site runs on HTTPS, so a plain HTTP page on the same host is not our own.
    schemes = ("https",) if get_settings().cookie_secure else ("http", "https")
    return (
        address.scheme in schemes
        and bool(address.netloc)
        and address.netloc == headers.get("host", "").lower()
    )
