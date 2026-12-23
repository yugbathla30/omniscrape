"""Market tables, quote pages and the ways finance sites write numbers. The markup imitates common layouts, not one site."""

import pytest

from omniscrape.contracts import FieldSpec, PageDocument, SchemaSpec
from omniscrape.extraction import values
from omniscrape.extraction.pipeline import extract_content
from omniscrape.extraction.text import tokens
from omniscrape.extraction.validate import conflicts, dedupe_keys, normalize_record, separate_rows
from omniscrape.extraction.vocab import identify


def schema(*fields: str, entity="stock", **types) -> SchemaSpec:
    text = {"symbol", "ticker", "name", "sector"}
    return SchemaSpec(
        entity=entity,
        fields=[FieldSpec(name=f, type=types.get(f, "text" if f in text else "number")) for f in fields],
    )


def read(html: str, wanted: SchemaSpec, url="https://markets.example/list"):
    drafts = extract_content(
        PageDocument(url=url, html=f"<html><body><nav><a href='/'>Home</a></nav>{html}</body></html>"),
        wanted,
        {"custom"},
    )
    return [
        {k: v for k, v in normalize_record(d.data, wanted)[0].items() if not k.startswith("_")}
        for d in drafts
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("52.3M", 52_300_000), ("2.95T", 2.95e12), ("45.6B", 45.6e9), ("19,93,210 Cr", 1993210e7), ("₹1.2 Lakh Cr", 1.2e12), ("12.5 lakh", 1_250_000), ("−1.25%", -1.25), ("-0.8", -0.8), ("▼ 0.35", -0.35),
        ("(1,204)", -1204), ("(1.25%)", 1.25), ("+0.35 (0.18%)", 0.35), ("2,45,678.90", 245678.90), ("1.234,56", 1234.56), ("0.00001234", 0.00001234), ("1,234.5678", 1234.5678), ("191.45", 191.45), ("A-12", 12), ("n/a", None),
    ],
)  # fmt: skip
def test_quantities(text, expected):
    assert values.parse_quantity(text) == (pytest.approx(expected) if expected is not None else None)


@pytest.mark.parametrize(
    ("label", "concept"),
    [
        ("% Chg", "change_percent"), ("Chg", "change"), ("Change %", "change_percent"), ("24h %", "change_percent"), ("pChange", "change_percent"), ("LTP", "last_price"), ("Last", "last_price"), ("lastPrice", "last_price"),
        ("P/E", "pe_ratio"), ("52W High", "high_52w"), ("52-Week Low", "low_52w"), ("Mkt Cap", "market_cap"), ("Vol.", "volume"), ("Prev. Close", "previous_close"), ("Symbol", "symbol"), ("Open", "open_price"), ("regularMarketChangePercent", "change_percent"),
    ],
)  # fmt: skip
def test_market_vocabulary(label, concept):
    assert identify(tokens(label), "security").concept == concept


def test_market_words_keep_their_everyday_meaning_elsewhere():
    assert identify(tokens("Open"), "job").concept != "open_price"
    assert identify(tokens("Stock"), "product").concept == "availability"
    assert identify(tokens("Price"), "product").concept == "price"


INDIAN = """<h1>Nifty 50</h1><table><thead><tr><th>Symbol</th><th>Company</th><th>LTP</th><th>Chg</th><th>% Chg</th><th>Volume</th><th>Mkt Cap (₹ Cr)</th></tr></thead><tbody>
<tr><td><a href="/s/RELIANCE">RELIANCE</a></td><td>Reliance Industries</td><td>2,945.60</td><td>-12.35</td><td>-0.42%</td><td>52.3L</td><td>19,93,210</td></tr>
<tr><td><a href="/s/TCS">TCS</a></td><td>Tata Consultancy</td><td>4,012.00</td><td>+31.10</td><td>0.78%</td><td>21.0L</td><td>14,51,600</td></tr>
<tr><td><a href="/s/INFY">INFY</a></td><td>Infosys</td><td>1,890.15</td><td>+5.05</td><td>0.27%</td><td>60.1L</td><td>7,84,000</td></tr></tbody></table>"""


def test_market_table_with_abbreviated_headers_and_units_in_the_header():
    first = read(
        INDIAN, schema("symbol", "name", "price", "change", "percent_change", "volume", "market_cap")
    )[0]
    assert first == {
        "symbol": "RELIANCE",
        "name": "Reliance Industries",
        "price": 2945.6,
        "change": -12.35,
        "percent_change": -0.42,
        "volume": 5_230_000,
        "market_cap": 19_932_100_000_000,
    }


def test_screener_rows_built_from_divs():
    rows = "".join(
        f'<div class="row_xk2"><a class="tk" href="/quote/{t}">{t}</a><fin-streamer data-field="regularMarketPrice">{p}</fin-streamer><fin-streamer data-field="regularMarketChangePercent">{c}</fin-streamer></div>'
        for t, p, c in (
            ("AAPL", "191.45", "-0.42%"),
            ("MSFT", "402.10", "+1.02%"),
            ("NVDA", "875.28", "+2.41%"),
        )
    )
    found = read(f"<main><div>{rows}</div></main>", schema("symbol", "price", "change_percent"))
    assert [(r["symbol"], r["price"], r["change_percent"]) for r in found] == [
        ("AAPL", 191.45, -0.42),
        ("MSFT", 402.1, 1.02),
        ("NVDA", 875.28, 2.41),
    ]


def test_quote_page_with_key_statistics_in_sibling_spans():
    stats = "".join(
        f"<li><span>{a}</span><span>{b}</span></li>"
        for a, b in (
            ("Previous Close", "192.26"),
            ("Open", "191.90"),
            ("Market Cap", "2.95T"),
            ("PE Ratio (TTM)", "29.8"),
            ("Volume", "52,330,100"),
            ("Sector", "Technology"),
        )
    )
    [record] = read(
        f'<main><h1>Apple Inc. (AAPL)</h1><span class="last-price">191.45</span><ul>{stats}</ul></main>',
        schema("name", "price", "previous_close", "open", "market_cap", "pe_ratio", "volume", "sector"),
    )
    assert record == {
        "name": "Apple Inc. (AAPL)",
        "price": 191.45,
        "previous_close": 192.26,
        "open": 191.9,
        "market_cap": 2.95e12,
        "pe_ratio": 29.8,
        "volume": 52_330_100,
        "sector": "Technology",
    }


def test_tiny_crypto_prices_keep_their_precision():
    html = "<table><tr><th>Coin</th><th>Price</th><th>24h %</th></tr><tr><td>Shiba Inu</td><td>$0.00001234</td><td>-3.1%</td></tr><tr><td>Pepe</td><td>$0.0000078</td><td>5.2%</td></tr></table>"
    found = read(html, schema("name", "price", "change_24h_percent", entity="coin"))
    assert [r["price"] for r in found] == [pytest.approx(1.234e-05), pytest.approx(7.8e-06)]


@pytest.mark.parametrize(
    ("printed", "amount"),
    [
        ("18.930", 18.93),
        ("0.125", 0.125),
        ("4,018.930", 4018.93),
        ("€0.125", 0.125),
        ("₹18.930", 18.93),
        ("120.000 €", 120_000),
        ("1.250,50 €", 1250.5),
        ("18,930", 18_930),
    ],
)
def test_one_dot_is_a_decimal_point_unless_the_currency_says_otherwise(printed, amount):
    wanted = schema("price", price="currency")
    assert normalize_record({"price": printed}, wanted)[0]["price_amount"] == amount


def test_a_long_price_series_keeps_every_month():
    """Gold cost the same for decades. Without their dates, those months look like one record."""
    wanted = schema("date", "price", entity="item", date="date", price="currency")
    rows = "".join(f"<tr><td>{day}</td><td>18.930</td></tr>" for day in ("1833-01", "1833-02", "1899-12-31"))
    found = read(f"<table><tr><th>Date</th><th>Price</th></tr>{rows}</table>", wanted)
    assert [row["date"] for row in found] == ["1833-01", "1833-02", "1899-12-31"]
    assert {row["price_amount"] for row in found} == {18.93}


@pytest.mark.parametrize("text", ["1833-13", "9999-01", "2026-1", "555-0123", "1200-05"])
def test_codes_are_not_months(text):
    assert not values.is_date(text)


@pytest.mark.parametrize(
    ("left", "right", "same"),
    [("KEY", "KEYS", False), ("SWK", "SWKS", False), ("F", "M", False), ("BRK.B", "BRK-B", True), ("aapl", "AAPL", True)],
)  # fmt: skip
def test_tickers_are_compared_letter_by_letter(left, right, same):
    wanted = SchemaSpec(
        entity="company", fields=[FieldSpec(name="symbol", identity=True), FieldSpec(name="sector")]
    )
    keys = [set(dedupe_keys("company", {"symbol": s}, wanted, "https://a.example/x.csv", False)) for s in (left, right)]  # fmt: skip
    assert bool({k for k in keys[0] & keys[1] if k.startswith("key:")}) is same
    assert conflicts({"symbol": left}, {"symbol": right}, wanted) is not same


def test_share_classes_with_one_company_name_stay_apart():
    wanted = SchemaSpec(entity="company", fields=[FieldSpec(name="name", identity=True), FieldSpec(name="symbol")])  # fmt: skip
    a, b = {"name": "Alphabet Inc.", "symbol": "GOOG"}, {"name": "Alphabet Inc.", "symbol": "GOOGL"}
    assert conflicts(a, b, wanted)


def test_equal_rows_of_one_file_are_not_duplicates():
    url = "https://a.example/prices.csv"
    assert separate_rows("fp:1", "csv", "csv", url, url)
    assert not separate_rows("key:1", "csv", "csv", url, url)  # they name the same thing
    assert not separate_rows("fp:1", "csv", "csv", url, "https://a.example/copy.csv")
    assert not separate_rows("fp:1", "repeated_blocks", "repeated_blocks", url, url)


def test_the_same_day_in_two_series_is_two_records():
    wanted = schema("date", "price", entity="item", date="date", price="currency")
    wanted.fields[0].identity = True
    row = {"date": "2016-05-15", "price": "46.74"}
    brent, again, wti = (set(dedupe_keys("item", row, wanted, f"https://a.example/{n}.csv", False)) for n in ("brent", "brent", "wti"))  # fmt: skip
    assert brent == again
    assert not brent & wti
