"""Payload shapes taken from public finance APIs: SEC EDGAR, FRED, Treasury, CoinGecko, Binance, Nasdaq Trader. Values shortened."""

import json

import orjson
import pytest

from omniscrape.contracts import FieldSpec, SchemaSpec
from omniscrape.errors import ExtractionError
from omniscrape.extraction.apis import is_open_address, parse_api
from omniscrape.extraction.documents import extract_document


def parse(url, body, schema=None, content_type="application/json", **kwargs):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return parse_api(url, content_type, raw, schema, **kwargs)


def test_objects_keyed_by_number():
    payload = parse(
        "https://www.sec.gov/files/company_tickers.json",
        {str(i): {"cik_str": i, "ticker": t, "title": t} for i, t in enumerate(("AAPL", "MSFT", "NVDA"))},
    )
    assert [r.data["ticker"] for r in payload.records] == ["AAPL", "MSFT", "NVDA"]


def test_one_list_per_column():
    body = {
        "name": "Apple Inc.",
        "formerNames": [{"name": "APPLE COMPUTER INC", "from": "1994", "to": "2007"}],
        "filings": {
            "recent": {
                "accessionNumber": ["a1", "a2", "a3"],
                "filingDate": ["2024-11-01", "2024-08-02", "2024-05-03"],
                "form": ["10-K", "10-Q", "10-Q"],
            },
            "files": [{"name": "x.json", "filingCount": 1000}],
        },
    }
    payload = parse("https://data.sec.gov/submissions/CIK0000320193.json", body)
    assert [r.data["form"] for r in payload.records] == ["10-K", "10-Q", "10-Q"]
    assert payload.records[0].data == {"accessionNumber": "a1", "filingDate": "2024-11-01", "form": "10-K"}


def test_rows_without_names():
    payload = parse(
        "https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT",
        [[1499040000000, "0.01634", "0.8"], [1499040060000, "0.0163", "0.81"]],
    )
    assert payload.records[1].data == {"column_1": 1499040060000, "column_2": "0.0163", "column_3": "0.81"}


@pytest.mark.parametrize(
    ("url", "body", "expected"),
    [
        ("https://api.stlouisfed.org/fred/v2/release/observations?release_id=52", {"has_more": True, "next_cursor": "ABC,1995-01-01", "series": [{"id": "A", "title": "t"}, {"id": "B", "title": "u"}]}, "release_id=52&next_cursor=ABC%2C1995-01-01"),
        ("https://api.example.com/v1/items", {"has_more": True, "next_cursor": "abc", "items": [{"id": 1, "title": "t"}, {"id": 2, "title": "u"}]}, "cursor=abc"),
        ("https://api.fiscaldata.treasury.gov/v2/debt", {"data": [{"record_date": "2026-12-18", "amount": "1"}], "meta": {"total-pages": 9}, "links": {"next": "&page%5Bnumber%5D=2&page%5Bsize%5D=1"}}, "page%5Bnumber%5D=2&page%5Bsize%5D=1"),
        ("https://api.coingecko.com/api/v3/coins/markets?per_page=2&page=1", [{"id": "bitcoin", "symbol": "btc"}, {"id": "ethereum", "symbol": "eth"}], "per_page=2&page=2"),
    ],
)  # fmt: skip
def test_next_page(url, body, expected):
    [following] = parse(url, body).next_urls
    assert following.split("?", 1)[1] == expected


def test_the_last_page_ends_it():
    assert (
        parse(
            "https://api.coingecko.com/api/v3/coins/markets?per_page=2&page=9", [{"id": "x", "symbol": "x"}]
        ).next_urls
        == []
    )
    assert (
        parse(
            "https://api.stlouisfed.org/fred/v2/x?a=1",
            {
                "has_more": False,
                "next_cursor": "z",
                "series": [{"id": "A", "title": "t"}, {"id": "B", "title": "u"}],
            },
        ).next_urls
        == []
    )


def test_market_fields_are_matched_to_the_request():
    schema = SchemaSpec(
        entity="coin",
        fields=[
            FieldSpec(name="name", required=True),
            FieldSpec(name="symbol"),
            FieldSpec(name="price", type="number"),
            FieldSpec(name="market_cap", type="number"),
            FieldSpec(name="change_24h_percent", type="number"),
        ],
    )
    body = [
        {
            "id": n.lower(),
            "name": n,
            "symbol": s,
            "current_price": p,
            "market_cap": m,
            "price_change_percentage_24h": c,
        }
        for n, s, p, m, c in (("Bitcoin", "btc", 87000, 1.7e12, -1.2), ("Ethereum", "eth", 3000, 3.6e11, 2.5))
    ]
    first = parse("https://api.coingecko.com/api/v3/coins/markets", body, schema).records[0].data
    assert (
        first["name"],
        first["symbol"],
        float(first["price"]),
        float(first["market_cap"]),
        float(first["change_24h_percent"]),
    ) == ("Bitcoin", "btc", 87000, 1.7e12, -1.2)


def test_rss_feed():
    body = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Markets</title><item><title>Stocks rise</title><link>https://news.example/a</link><pubDate>Tue, 22 Dec 2026 10:00:00 GMT</pubDate><description>Shares gained.</description></item></channel></rss>"""
    payload = parse("https://news.example/markets?format=rss", body, content_type="application/rss+xml")
    assert payload.kind == "feed"
    assert payload.records[0].data["title"] == "Stocks rise" and "2026-12-22" in str(payload.records[0].data)


def _feed(titles, link="https://pypi.org/project/{}/", site="Newest packages"):
    items = "".join(
        f"<item><title>{t}</title><link>{link.format(t.split()[0])}</link><description>About {t}</description></item>"
        for t in titles
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>{site}</title>{items}</channel></rss>'.encode()


PACKAGE = SchemaSpec(
    entity="package",
    fields=[FieldSpec(name="name", required=True), FieldSpec(name="version"), FieldSpec(name="summary")],
)


@pytest.mark.parametrize(
    ("titles", "names"),
    [
        (
            ["red added to PyPI", "blue kit added to PyPI", "green added to PyPI"],
            ["red", "blue kit", "green"],
        ),
        (["Red - The Shop", "Blue - The Shop", "Green - The Shop"], ["Red", "Blue", "Green"]),
        (
            ["Red in Berlin", "Blue in Berlin", "Green in Berlin"],
            ["Red in Berlin", "Blue in Berlin", "Green in Berlin"],
        ),
        (["Red - Large", "Blue - Large", "Green - Small"], ["Red - Large", "Blue - Large", "Green - Small"]),
    ],
)
def test_what_every_title_of_a_feed_ends_with_is_dropped(titles, names):
    payload = parse("https://pypi.org/rss/packages.xml", _feed(titles), PACKAGE, "application/rss+xml")
    assert [r.data["name"] for r in payload.records] == names
    assert not payload.versions_only


def test_a_feed_of_releases_names_the_item_and_its_version():
    body = _feed(
        ["2.1.0", "2.0.0rc1", "v1.9"], "https://pypi.org/project/amazon-kit/{}/", "Releases of amazon-kit"
    )
    payload = parse(
        "https://pypi.org/rss/project/amazon-kit/releases.xml", body, PACKAGE, "application/rss+xml"
    )
    assert [(r.data["name"], r.data["version"]) for r in payload.records] == [
        ("amazon-kit", "2.1.0"),
        ("amazon-kit", "2.0.0rc1"),
        ("amazon-kit", "v1.9"),
    ]
    assert payload.versions_only


def test_entity_bombs_and_html_are_refused():
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]><x><y>&b;</y></x>'
    for body, kind in (
        (bomb, "application/xml"),
        (b"<!doctype html><html></html>", "application/json"),
        (b"not json", "application/json"),
    ):
        with pytest.raises(ExtractionError):
            parse("https://x.example/api", body, content_type=kind)


def test_pipe_delimited_text_file():
    body = b"Symbol|Security Name|Market Category|Test Issue\r\nAAPL|Apple Inc. - Common Stock|Q|N\r\nMSFT|Microsoft Corporation - Common Stock|Q|N\r\nFile Creation Time: 1222202617:01|||\r\n"
    rows = [
        d.data
        for d in extract_document(
            "https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt", "text/plain", body, None
        )
        if d.record_type == "table_row"
    ]
    assert [r["Symbol"] for r in rows] == ["AAPL", "MSFT"]
    assert rows[0]["Security Name"] == "Apple Inc. - Common Stock"


def test_ordinary_text_is_not_a_table():
    drafts = extract_document(
        "https://x.example/notes.txt",
        "text/plain",
        b"First line, with a comma.\nSecond line.\nA | here\nFourth line, again.\n",
        None,
    )
    assert [d.record_type for d in drafts] == ["document"]


# --------------------------------------------------------------------------- shapes seen on the real services, December 2026


def test_a_missing_value_written_as_text_is_missing():
    row = {"record_date": "2026-10-30", "cusip": "91282CRR4", "security_type": "Note", "high_yield": "null"}
    body = orjson.dumps({"data": [row, row], "meta": {"total-count": 11154}, "links": {"next": "&page%5Bnumber%5D=2&page%5Bsize%5D=2"}})  # fmt: skip
    url = (
        "https://api.fiscaldata.treasury.gov/v1/accounting/od/auctions_query?sort=-auction_date&page[size]=2"
    )
    payload = parse_api(url, "application/json", body, None)
    assert payload.records[0].data["high_yield"] is None
    assert payload.next_urls and payload.total == 11154


def test_the_credit_of_a_picture_is_not_the_article():
    body = b"""<?xml version="1.0"?><rss xmlns:media="http://search.yahoo.com/mrss/" xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0"><channel>
      <title>Markets</title><item><title>Stocks rise</title><link>https://news.example/a</link><dc:creator>Jane Doe</dc:creator>
      <media:content url="https://img.example/1.jpg" medium="image"><media:credit>Reuters</media:credit></media:content></item></channel></rss>"""
    data = parse_api("https://news.example/rss", "application/rss+xml", body, None).records[0].data
    assert "content" not in data
    assert (data["image"], data["image_credit"], data["author"]) == ("https://img.example/1.jpg", "Reuters", "Jane Doe")  # fmt: skip


def test_markup_inside_a_word_leaves_no_gap():
    body = b"<rss><channel><item><title><![CDATA[34<sup>th</sup> Meeting in <b>Mumbai</b>.]]></title><link>https://rbi.example/1</link></item></channel></rss>"
    assert parse_api("https://rbi.example/rss", "text/xml", body, None).records[0].data["title"] == "34th Meeting in Mumbai."  # fmt: skip


def test_price_candles_get_the_names_from_the_documentation():
    row = [1640995200000, "46216.93", "47954.63", "46208.37", "47722.65", "19604.4", 1641081599999, "924955334.08", 714899, "9942.36", "469099672.6", "0"]  # fmt: skip
    payload = parse_api("https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT", "application/json", orjson.dumps([row, row]), None)  # fmt: skip
    data = payload.records[0].data
    assert (data["open_time"], data["open"], data["close"], data["trades"]) == ("2022-01-01T00:00:00+00:00", "46216.93", "47722.65", 714899)  # fmt: skip


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://x.example/api/v1/prices?page=2", True),
        ("https://x.example/api/data-set/12", True),
        ("https://x.example/services/api/accounting/od/auctions", True),
        ("https://x.example/updates/latest.json", True),
        ("https://x.example/api/lm/remove-premium-icon", False),
        ("https://x.example/mapi/api/metered/avail/userBenefits/lm", False),
        ("https://x.example/api/watchlist", False),
        ("https://staging.x.example/api/prices", False),
        ("https://pre-prod.x.example/api/prices", False),
        ("https://latest.x.example/api/prices", True),
    ],
)
def test_addresses_that_act_or_belong_to_the_visitor_are_never_opened(url, ok):
    assert is_open_address(url) is ok


def test_a_sitemap_is_not_data():
    body = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
    <url><loc>https://x.example/a</loc><lastmod>2026-12-08</lastmod></url><url><loc>https://x.example/b</loc><lastmod>2026-12-08</lastmod></url></urlset>"""
    assert parse("https://x.example/spa/sitemap.xml", body, None, "application/xml").records == []
