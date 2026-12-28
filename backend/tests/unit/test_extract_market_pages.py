"""What real market pages do that a tidy table doesn't: signs shown as arrows, icon fonts, sort hints, titles between rows, paywalls."""

import json

import pytest

from omniscrape.contracts import FieldSpec, PageDocument, SchemaSpec
from omniscrape.enums import ErrorClass
from omniscrape.extraction.dom import dom_of
from omniscrape.extraction.pipeline import analyze_page, extract_content
from omniscrape.extraction.structured import extract_structured_records
from omniscrape.extraction.tables import extract_table_rows

ICON = "\U000f033e"


def page(body, head=""):
    return PageDocument(url="https://x.example/", html=f"<html><head>{head}</head><body>{body}</body></html>")


def rows(body):
    return [record.data for record in extract_table_rows(page(f"<h1>Prices</h1>{body}"))]


@pytest.mark.parametrize(
    ("html", "text"),
    [
        ('<span class="gecko-down"><i class="fas fa-caret-down"></i> 0.9%</span>', "-0.9%"),
        ('<span class="gecko-up"><i class="fas fa-caret-up"></i> 0.9%</span>', "0.9%"),
        (f'<p>96.61 <span data-icon-name="diagonalDownArrow">{ICON}</span> 6.74%</p>', "96.61 -6.74%"),
        (f'<p>96.61 <span data-icon-name="diagonalUpArrow">{ICON}</span> 6.74%</p>', "96.61 6.74%"),
        ("<b>▼ 2.3%</b> <b>▲ 1.1%</b>", "-2.3% 1.1%"),
        ("<span>▼</span><span>2.3%</span>", "-2.3%"),
        ('<svg aria-label="Down"><path/></svg> 4.4%', "-4.4%"),
        ('<span>1.2% <i class="icon-arrow-down"></i></span>', "-1.2%"),
        ('<span class="change negative">-3.2%</span>', "-3.2%"),
        ('<span class="change negative">3.2%</span>', "-3.2%"),
        ('<span class="down">0.00%</span>', "0.00%"),
        # Not falls: a price that ticked down, a menu, a sale, prose, a sorted header.
        ('<div class="price-down">$1.20</div>', "$1.20"),
        ('<button class="dropdown">All 20%</button>', "All 20%"),
        ('<i class="fa-chevron-down"></i> 20%', "20%"),
        ('<span class="text-danger">20% off</span>', "20% off"),
        ('<p>a loss of 20% in <b class="loss">a year</b></p>', "a loss of 20% in a year"),
        ('<a class="download">Report 20%</a>', "Report 20%"),
        # From Coinbase and Bank of America: a star with "scaledDown" in its class before a yield, and a label that starts with "Down".
        (
            '<p><a class="scaledDownCss-s1o" aria-label="Add USDC"></a> USDC • 3.75% APY</p>',
            "USDC • 3.75% APY",
        ),
        ('<p><i class="arrow-down"></i> USDC • 3.75% APY</p>', "USDC • 3.75% APY"),
        ('<button aria-label="Down payment">Down payment 5% or more</button>', "Down payment 5% or more"),
    ],
)
def test_a_fall_keeps_its_sign(html, text):
    assert dom_of(page(html)).root.text() == text


def test_an_icon_that_nobody_explains_is_reported():
    body = "".join(
        f'<tr><td></td><td>{ICON} {name}</td><td><img alt=""></td><td>{price}</td><td>{ICON} {change}%</td><td><button>Buy</button></td></tr>'
        for name, price, change in (
            ("Bitcoin", "$1", "6.74"),
            ("Tether", "$2", "0.00"),
            ("Solana", "$3", "5.9"),
        )
    )
    head = f"<tr><th></th><th>Asset</th><th>Chart</th><th>Price {ICON}</th><th>Change</th><th></th></tr>"
    found = rows(f"<table><thead>{head}</thead><tbody>{body}</tbody></table>")
    # No icon characters, no empty chart column, no column of buttons.
    assert found[0] == {
        "Asset": "Bitcoin",
        "Price": "$1",
        "Change": "6.74%",
        "_table": "Prices",
        "_row": 1,
        "_sign_unknown": ["Change"],
    }
    assert "_sign_unknown" not in found[1]


def test_titles_between_rows_go_with_the_rows_below():
    lines = [
        ("Federal funds", "4.14"),
        ("Commercial paper", ""),
        ("Nonfinancial", ""),
        ("1-month", "4.20"),
        ("2-month", "n.a."),
        ("Financial", ""),
        ("1-month", "4.30"),
        ("Treasury bills", ""),
        ("4-week", "4.00"),
        ("3-month", "4.01"),
        ("6-month", "4.02"),
    ]
    body = "".join(f"<tr><td>{a}</td><td>{b}</td><td>{b}</td></tr>" for a, b in lines)
    found = rows(f"<table><tr><th>Instrument</th><th>15 Dec</th><th>16 Dec</th></tr>{body}</table>")
    assert [(r["Instrument"], r.get("_section")) for r in found] == [
        ("Federal funds", None),
        ("1-month", "Commercial paper / Nonfinancial"),
        ("2-month", "Commercial paper / Nonfinancial"),
        ("1-month", "Financial"),
        ("4-week", "Treasury bills"),
        ("3-month", "Treasury bills"),
        ("6-month", "Treasury bills"),
    ]


def test_a_percentage_takes_the_sign_of_the_change_beside_it():
    lines = (
        ("Reliance", "₹1,229.20 -5.80 (0.47%)"),
        ("L&T", "₹4,279.30 20.30 (0.48%)"),
        ("Range", "5-10 (3%)"),
    )
    body = "".join(f"<tr><td>{a}</td><td>{b}</td></tr>" for a, b in lines)
    found = rows(f"<table><tr><th>Company</th><th>Price</th></tr>{body}</table>")
    assert [r["Price"] for r in found] == ["₹1,229.20 -5.80 (-0.47%)", "₹4,279.30 20.30 (0.48%)", "5-10 (3%)"]


def test_dates_and_figures_without_a_header_get_names():
    lines = (
        ("Jan 2016:", "93.17"),
        ("Dec 2015:", "96.27"),
        ("Nov 2015:", "96.65"),
        ("Oct 2015:", "101.96"),
        ("View All", ""),
    )
    body = "".join(f"<tr><td>{a}</td><td>{b}</td></tr>" for a, b in lines)
    assert rows(f"<table>{body}</table>")[0] == {
        "Date": "Jan 2016",
        "Value": "93.17",
        "_table": "Prices",
        "_row": 1,
    }


def test_notes_in_headers_and_second_copies_of_a_table_are_left_out():
    note = '<a href="#fn1" title="footnote 1"><sup>1</sup></a>'
    table = f"<table><tr><th>Month</th><th>M2 {note}</th></tr><tr><td>July</td><td>22,000.1</td></tr><tr><td>June</td><td>21,998.1</td></tr></table>"
    found = rows(table + table)
    assert [r["M2"] for r in found] == ["22,000.1", "21,998.1"]


def test_one_row_without_values_is_data():
    body = "".join(
        f"<tr><td>{a}</td><td>{b}</td><td>{b}</td></tr>" for a, b in (("A", "1"), ("B", ""), ("C", "3"))
    )
    assert len(rows(f"<table><tr><th>Name</th><th>Bid</th><th>Ask</th></tr>{body}</table>")) == 3


def test_what_only_a_screen_reader_says_is_not_the_header():
    found = rows(
        "<table><thead><tr><th>Country <span> , not sorted</span></th><th>Yield: activate to sort column ascending</th><th>1 Day (sorted descending)</th><th>Sort code</th></tr></thead>"
        "<tr><td>Italy <svg><title>Chevron Right</title></svg></td><td>4.28%</td><td>+7</td><td>a</td></tr><tr><td>Spain Chevron Right</td><td>3.1%</td><td>–2</td><td>b</td></tr></table>"
    )
    assert found[1] == {
        "Country": "Spain",
        "Yield": "3.1%",
        "1 Day": "–2",
        "Sort code": "b",
        "_table": "Prices",
        "_row": 2,
    }
    assert found[0]["Country"] == "Italy"


def _article(**extra):
    data = {"@context": "https://schema.org", "@type": "NewsArticle", "headline": "Inside", **extra}
    text = "The company had always been careful with its money, and this time was different. " * 40
    return page(
        f"<article><h1>Inside</h1><p>{text}</p></article>",
        f'<script type="application/ld+json">{json.dumps(data)}</script>',
    )


def test_an_article_marked_as_not_free_is_left_alone_even_when_it_was_delivered():
    part = {"@type": "WebPageElement", "isAccessibleForFree": False, "cssSelector": ".paywall"}
    for closed in (part, [part]):
        assert (
            analyze_page(_article(hasPart=closed), scope_domain=lambda _: True).restriction
            is ErrorClass.PAYWALL
        )
    for free in ({}, {"hasPart": {**part, "isAccessibleForFree": True}}, {"isAccessibleForFree": True}):
        assert analyze_page(_article(**free), scope_domain=lambda _: True).restriction is None


def test_menus_and_pieces_of_text_in_scripts_are_not_records():
    menu = {
        "menuItems": {
            "markets": [
                {"id": f"I{n}", "label": f"Index {n}", "url": f"/quote/{n}", "text": f"I{n}"}
                for n in range(8)
            ]
        }
    }
    story = {
        "story": {
            "body": {
                "content": [
                    {
                        "type": "paragraph",
                        "data": {},
                        "content": [{"type": "text", "value": "Over the past months"}],
                    }
                    for _ in range(8)
                ]
            }
        }
    }
    funds = {
        "funds": [
            {"ticker": f"F{n}", "name": f"Fund {n}", "price": 10 + n, "currency": "USD"} for n in range(8)
        ]
    }

    def found(value):
        body = f'<script type="application/json" id="state">{json.dumps(value)}</script>'
        return [
            r
            for r in extract_structured_records(page(body), None, "https://x.example/")
            if r.method == "embedded_json"
        ]

    assert found(menu) == [] and found(story) == []
    assert len(found(funds)) == 8


def test_a_table_read_into_named_fields_is_not_listed_a_second_time():
    results = "<h2>Results</h2><table><tr><th>Company</th><th>Net income</th><th>Auditor</th></tr>" + "".join(
        f"<tr><td>Company {n}</td><td>$ ({n},204)</td><td>Firm {n}</td></tr>" for n in range(1, 5)
    )
    offices = "<h2>Offices</h2><table><tr><th>City</th><th>Floors</th></tr>" + "".join(
        f"<tr><td>City {n}</td><td>{n}</td></tr>" for n in range(1, 5)
    )
    doc = page(f"{results}</table>{offices}</table>")
    wanted = SchemaSpec(
        entity="company",
        fields=[FieldSpec(name="company"), FieldSpec(name="net_income", type="currency")],
    )
    other = SchemaSpec(entity="ship", fields=[FieldSpec(name="tonnage", type="number")])

    def kinds(schema, *data_types):
        found = extract_content(doc, schema, {"custom", "tables", *data_types})
        return sorted(
            {"Company" if "Company" in r.data else "City" if "City" in r.data else "record" for r in found}
        )

    assert kinds(wanted) == ["City", "record"]
    assert kinds(other) == ["City", "Company"]  # nothing fitted, so the rows are all there is
    assert kinds(wanted, "articles") == [
        "City",
        "Company",
        "record",
    ]  # a guessed schema has no column for the auditor
