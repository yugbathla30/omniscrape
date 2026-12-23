"""The finance catalog and the check of what an address answers."""

from __future__ import annotations

import pytest
from test_api_support import (
    Account,
    anna_fixture,  # noqa: F401
    app_fixture,  # noqa: F401
    ben_fixture,  # noqa: F401
)

from omniscrape.contracts import JobConfig
from omniscrape.sources.catalog import SOURCES, source_for

pytestmark = pytest.mark.integration


def test_presets_are_valid_and_only_use_addresses_meant_for_programs():
    for source in SOURCES.values():
        assert source.access not in ("licensed", "account") or not source.presets, source.id
        for preset in source.presets:
            config = JobConfig.model_validate(preset.config)
            assert config.crawl_delay_seconds >= 0.2
            assert "browser" not in config.bot_types
            assert all(source_for(url) for url in config.start_urls), preset.id


@pytest.mark.parametrize(
    ("url", "source_id"),
    [
        ("https://finance.yahoo.com/quote/AAPL", "yahoo-finance"),
        ("https://data.sec.gov/x", "sec-edgar"),
        ("https://notsec.gov/", None),
        ("https://example.com", None),
    ],
)
def test_addresses_find_their_source(url, source_id):
    found = source_for(url)
    assert (found.id if found else None) == source_id


@pytest.mark.parametrize(
    ("path", "verdict"),
    [("/jobs", "open"), ("/spa", "needs_browser"), ("/private/secret", "robots"), ("/captcha", "bot_check"), ("/login-wall", "sign_in"), ("/paywall", "paywall"), ("/status/403", "refused"), ("/status/404", "not_found"), ("/api/v1/listings", "open")],
)  # fmt: skip
async def test_verdicts(db, redis, site, anna: Account, path, verdict):
    check = await anna.ok("POST", "/sources/check", json={"url": f"{site}{path}"})
    assert check["verdict"] == verdict, check
    assert check["reason"]


async def test_private_and_malformed_addresses(db, redis, anna: Account):
    check = await anna.ok("POST", "/sources/check", json={"url": "http://169.254.169.254/latest"})
    assert check["verdict"] == "failed" and "private" in check["reason"] + check["suggestion"]
    await anna.error("POST", "/sources/check", 422, json={"url": "ftp://example.com"})
    message = await anna.error(
        "POST", "/sources/check", 422, json={"url": "example.com", "identity": "Mozilla/5.0 a@b.com"}
    )
    assert "pose" in message


async def test_the_last_check_is_remembered_per_person(db, redis, anna: Account, ben: Account, monkeypatch):
    from omniscrape.contracts import SiteProfile
    from omniscrape.detection import engine

    async def fake(url, fetcher):
        return SiteProfile(url=url, final_url=url, domain="yahoo.com", status_code=200), None

    monkeypatch.setattr(engine, "inspect_site", fake)
    check = await anna.ok("POST", "/sources/check", json={"url": "https://finance.yahoo.com/quote/AAPL"})
    assert check["source_id"] == "yahoo-finance" and "official route" in check["suggestion"]
    catalog = await anna.ok("GET", "/sources")
    assert {s["id"]: s["last_check"] for s in catalog["items"]}["yahoo-finance"]["url"].endswith("/AAPL")
    assert all(s["last_check"] is None for s in (await ben.ok("GET", "/sources"))["items"])


@pytest.fixture
def practice(site, monkeypatch):
    """Catalog entries that point at the local test website."""
    from omniscrape.sources.models import Preset, Source

    def preset(key, path, **config):
        return Preset(id=key, label=key, description="", config={"start_urls": [f"{site}{path}"], **config})

    source = Source(id="practice", name="Practice", region="Global", category="markets", access="open", homepage=site, domains=["127.0.0.1"], summary="", presets=[
        preset("feed", "/feed.xml"), preset("pages", "/api/v1/listings"), preset("empty", "/openapi.json"), preset("gone", "/status/404"),
        preset("sheet", "/docs/data.csv", bot_types=["document"]),
    ])  # fmt: skip
    monkeypatch.setitem(SOURCES, "practice", source)
    return {item.id: item.config["start_urls"][0] for item in source.presets}


@pytest.mark.parametrize(
    ("preset", "records", "more"),
    [("feed", 7, False), ("pages", 8, True), ("sheet", None, False)],
)
async def test_checking_a_preset_reads_the_data(db, redis, anna: Account, practice, preset, records, more):
    check = await anna.ok("POST", "/sources/check", json={"url": practice[preset]})
    assert check["verdict"] == "open", check
    assert check["records"] == records or (records is None and check["records"] > 1)
    assert check["more"] is more and check["sample"]
    again = await anna.ok("GET", "/sources")
    assert {s["id"]: s["last_check"] for s in again["items"]}["practice"]["records"] == check["records"]


async def test_a_preset_without_data_does_not_count_as_open(db, redis, anna: Account, practice):
    check = await anna.ok("POST", "/sources/check", json={"url": practice["gone"]})
    assert (check["verdict"], check["records"]) == ("not_found", None)


async def test_the_command_line_check(practice, capsys):
    from omniscrape.sources.check import check_all

    good, bad = await check_all(["practice"], "")
    printed = capsys.readouterr().out
    assert good == 3 and bad == 2, printed
    assert "7 records" in printed and "8+ records" in printed and "FAIL" in printed
