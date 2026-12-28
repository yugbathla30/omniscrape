"""What people ask for comes back as a field with the same words. A term that is torn apart or "corrected" goes missing quietly."""

import re

import pytest

from omniscrape.contracts import JobConfig
from omniscrape.planner.rules import plan_with_rules
from omniscrape.planner.text import correct_word

CONFIG = JobConfig(start_urls=["https://example.com"])

TERMS = {
    "stock": """open, open price, open interest, high, low, close, closing price, previous close, adjusted close, last, last traded price, LTP,
        settlement price, day high, day low, 52 week high, 52-week low, 52W high, all time high, volume, average volume, traded value, turnover,
        VWAP, bid, ask, bid size, spread, change, 24h change, 7d change, YTD return, 1Y return, 5Y CAGR, market cap, circulating supply,
        PE ratio, PEG ratio, price to book, enterprise value, EPS, earnings per share, dividend yield, ex-dividend date, record date, payout ratio,
        book value, face value, beta, sharpe ratio, standard deviation, ROE, ROCE, return on equity, debt to equity, current ratio, gross margin,
        revenue, net sales, operating profit, net income, EBITDA, free cash flow, capex, total assets, total liabilities, net debt, cash and equivalents,
        shares outstanding, free float, promoter holding, FII holding, short interest, strike price, expiry date, implied volatility, delta, theta,
        lot size, premium, coupon rate, yield to maturity, maturity date, credit rating, issue size, price band, listing date, allotment date, NAV,
        AUM, expense ratio, exit load, fund manager, benchmark, ISIN, CUSIP, sector, analyst rating, target price, support, resistance, RSI,
        50 day moving average, interest rate, buying rate, gold rate, tick size, filing date, form type, fiscal year""",
    "job": """salary, hourly rate, years of experience, required skills, qualifications, benefits, employment type, work mode, department, seniority,
        date posted, application deadline, company size, visa sponsorship, start date, reference number, recruiter, notice period""",
    "product": """price, sale price, MRP, discount percentage, brand, SKU, model number, color, available sizes, material, weight, dimensions,
        stock status, seller, shipping cost, delivery time, warranty, thumbnail, specifications, barcode, EAN, condition,
        unit price, pack size, ingredients, best seller rank, tablet""",
    "property": """monthly rent, security deposit, bedrooms, square footage, carpet area, lot size, year built, floor, parking, HOA fees, agent phone,
        days on market, price per sqft, possession date, zip code, lease term, available from, energy rating""",
    "event": "start time, end date, venue, organizer, ticket price, tickets, ticket link, speakers, band, age limit, registration link",
    "movie": "release year, director, cast, runtime, IMDb rating, votes, budget, box office, awards, metascore, seasons, episodes",
    "player": "position, height, market value, contract expiry, yellow cards, goal difference, strike rate, wickets, runs, innings, high score",
    "repository": "stars, forks, license, last commit, open issues, pull requests, contributors, latest release, weekly downloads",
}  # fmt: skip
CASES = [(record, term.strip()) for record, terms in TERMS.items() for term in terms.split(",")]


def stems(text: str) -> set[str]:
    words = re.findall(r"[a-z]+|\d+[a-z]*", text.lower())
    return {
        re.sub(r"(ies|es|e|s|y)$", "", word)
        for word in words
        if word not in ("to", "and", "of", "per", "from")
    }


@pytest.mark.parametrize(("record", "term"), CASES, ids=[f"{r}: {t}" for r, t in CASES])
def test_a_term_comes_back_as_a_field(record, term):
    for sentence in (
        f"Get name, {term} and website of every {record}.",
        f"Extract name, website, {term} from the table",
    ):
        plan = plan_with_rules(sentence, CONFIG)
        names = [field.name for field in plan.extraction_schema.fields]
        assert any(stems(term) <= stems(name) for name in names), (sentence, names)
        assert "website" in names


@pytest.mark.parametrize(
    ("asked", "field"),
    [
        ("P/E", "pe_ratio"), ("P/B ratio", "pb_ratio"), ("forward P/E", "forward_pe"), ("EV/EBITDA", "ev_ebitda"), ("D/E ratio", "debt_to_equity"), ("% change", "change_percent"), ("change %", "change_percent"), ("chg (%)", "change_percent"),
        ("change in OI", "change_in_open_interest"), ("24h", "change_24h"), ("7d %", "change_7d"),
    ],
)  # fmt: skip
def test_market_shorthand(asked, field):
    plan = plan_with_rules(f"Get symbol, {asked}, price and volume of every stock", CONFIG)
    assert [f.name for f in plan.extraction_schema.fields] == ["symbol", field, "price", "volume"]


def test_high_and_low_with_a_slash_are_two_fields():
    plan = plan_with_rules("Get name, 52 week high/low, day's high/low and bid/ask of every stock", CONFIG)
    names = [f.name for f in plan.extraction_schema.fields]
    assert names == ["name", "week_high_52", "week_low_52", "day_high", "day_low", "bid", "ask"]


def test_the_same_field_twice_is_one_field():
    plan = plan_with_rules("Get symbol, price and symbol from the table", CONFIG)
    assert [f.name for f in plan.extraction_schema.fields] == ["symbol", "price"]


@pytest.mark.parametrize(
    ("sentence", "record"),
    [
        ("Get all tablets with name and price", "tablet"), ("Get all tickets with price, date and venue", "ticket"), ("Get name and price of all socks", "sock"), ("Get all tires with size and price", "tire"), ("Get tips from the page", "tip"),
    ],
)  # fmt: skip
def test_real_words_are_not_corrected(sentence, record):
    plan = plan_with_rules(sentence, CONFIG)
    assert (plan.extraction_schema.entity, plan.data_types) == (record, ["custom"])


def test_typos_still_are():
    typos = {
        "prodcuts": "products",
        "thier": "their",
        "adress": "address",
        "compnay": "company",
        "seperate": "separate",
    }
    assert {typo: correct_word(typo) for typo in typos} == typos
