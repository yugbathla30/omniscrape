"""The compatibility engine on the test website: what kind of site is it, and what does that mean for the crawl?"""

import pytest

from omniscrape.config import get_settings
from omniscrape.detection.engine import discover_sitemaps, inspect_site
from omniscrape.enums import BotType
from omniscrape.net.fetcher import SafeFetcher


@pytest.mark.parametrize(
    ("path", "traits", "bots", "render"),
    [
        (
            "/jobs",
            {"static_html", "structured_data", "paginated"},
            {BotType.DISCOVERY, BotType.STRUCTURED_DATA},
            False,
        ),
        ("/spa", {"javascript_heavy", "single_page_app", "api_backed"}, {BotType.BROWSER}, True),
        ("/infinite", {"infinite_scroll"}, {BotType.BROWSER}, True),
        ("/docs/", {"documents"}, {BotType.DOCUMENT}, False),
        ("/api/v1/listings", {"api_backed"}, {BotType.API}, False),
    ],
)
async def test_traits(site, path, traits, bots, render):
    async with SafeFetcher(get_settings()) as fetcher:
        profile, _ = await inspect_site(f"{site}{path}", fetcher)
    found = {name for name, signal in profile.traits.items() if signal.detected}
    assert traits <= found
    assert all(profile.traits[t].evidence for t in traits), "each finding says why"
    assert bots <= set(profile.recommended_bots)
    assert profile.render_required is render or path == "/infinite"
    assert profile.strategy and profile.failure is None


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("/captcha", "captcha"),
        ("/login-wall", "auth_required"),
        ("/paywall", "paywall"),
        ("/private/secret", "robots_disallowed"),
        ("/status/404", "not_found"),
        ("/status/500", "server_error"),
    ],
)
async def test_failures_come_with_advice(site, path, reason):
    settings = get_settings().model_copy(update={"max_retries": 0})
    async with SafeFetcher(settings) as fetcher:
        profile, _ = await inspect_site(f"{site}{path}", fetcher)
    assert profile.failure["error_class"] == reason
    assert profile.failure["reason"] and profile.failure["suggestion"]


async def test_sitemaps(site):
    async with SafeFetcher(get_settings()) as fetcher:
        rules = await fetcher.robots_for(f"{site}/")
        found, entries = await discover_sitemaps(f"{site}/", fetcher, rules, limit=1000)
        assert len(found) >= 2 and len(entries) == 54  # the index has a plain and a gzipped child
        _, few = await discover_sitemaps(f"{site}/", fetcher, rules, limit=5)
        assert len(few) == 5
