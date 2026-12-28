"""Numbers and amounts, the way websites write them. A misread one is worse than a missing one, because nobody notices it."""

import random

import pytest

from omniscrape.contracts import FieldSpec, SchemaSpec
from omniscrape.extraction import values
from omniscrape.extraction.validate import normalize_record


def read(name: str, value, kind: str = "number"):
    """The number that ends up in the record, and the codes of what was reported about it."""
    data, issues = normalize_record(
        {name: value}, SchemaSpec(entity="item", fields=[FieldSpec(name=name, type=kind)])
    )
    return data.get(f"{name}_amount") if kind == "currency" else data[name], {
        issue["code"] for issue in issues
    }


def grouped(digits: str, separator: str, indian: bool = False) -> str:
    head, parts, size = digits, [], 3
    while head:
        parts.insert(0, head[-size:])
        head, size = head[:-size], 2 if indian else 3
    return separator.join(parts)


STYLES = {
    "1234.5": lambda whole, rest: whole + (f".{rest}" if rest else ""),
    "1,234.5": lambda whole, rest: grouped(whole, ",") + (f".{rest}" if rest else ""),
    "1.234,5": lambda whole, rest: grouped(whole, ".") + (f",{rest}" if rest else ""),
    "1 234,5": lambda whole, rest: grouped(whole, "\u202f") + (f",{rest}" if rest else ""),
    "1’234.5": lambda whole, rest: grouped(whole, "’") + (f".{rest}" if rest else ""),
    "1,23,456.7": lambda whole, rest: grouped(whole, ",", indian=True) + (f".{rest}" if rest else ""),
}
SIGNS = {
    1: ["{}", "+{}", "${}", "{} €", "€ {}", "USD {}", "{} USD", "₹{}"],
    -1: ["-{}", "−{}", "({})", "-${}", "$-{}", "(${})", "$({})", "$ ({})", "-{} €", "−{} €", "USD -{}", "-{} USD", "-₹{}"],
}  # fmt: skip


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("sign", SIGNS)
def test_what_a_site_prints_is_what_comes_back(style, sign):
    made = random.Random(f"{style}{sign}")
    for _ in range(250):
        whole = str(made.randint(0, 10 ** made.choice([3, 5, 9, 14, 20])))
        rest = "".join(made.choice("0123456789") for _ in range(made.choice([0, 1, 2, 2, 4, 8, 14])))
        if not rest and style == "1.234,5" and 3 < len(whole) < 7:
            continue  # "1.234" can be read both ways
        text = made.choice(SIGNS[sign]).format(STYLES[style](whole, rest))
        expected = sign * float(f"{whole}.{rest or 0}")
        for kind in ("number", "currency"):
            assert read("result_2023", text, kind) == (pytest.approx(expected, rel=1e-12), set()), (
                kind,
                text,
            )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1234567890123456789", 1234567890123456789), ("9,999,999,999,999,999", 9999999999999999), ("420690000000000000000123", 4.20690000000000000000123e23), ("4.2069e23", 4.2069e23), ("1.2E+15", 1_200_000_000_000_000),
        ("8.7e-06", 0.0000087), ("0.0000000000001234", 1.234e-13), ("0,125", 0.125), ("1 234,567", 1234.567), (".5", 0.5), ("No.5", 5), ("118234.12345678", 118234.12345678), ("1.2.3", 1.2), ("1e999", None), ("9" * 400, None),
        (1234567890123456, 1234567890123456), (189.3000030517578, 189.3000030517578), (10**400, None), (2**63, float(2**63)),
    ],
)  # fmt: skip
def test_long_and_small_numbers_keep_their_digits(text, expected):
    value, _ = read("supply", text)
    assert value == expected and type(value) is type(expected)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("5 billions", 5e9), ("3 lakhs", 3e5), ("₹1 crore 20 lakh", 1.2e7), ("₹85 L", 8.5e6), ("₹299 L", 299), ("$5MM", 5e6), ("12,3 Mrd. EUR", 12.3e9), ("3,2 Mio. €", 3.2e6), ("1,2 Bio. €", 1.2e12), ("5.234 T€", 5_234_000), ("€1.5T", 1.5e12),
        ("5 Mds€", 5e9), ("5 mil millones €", 5e9), ("2,5 mld zł", 2.5e9), ("3 mln €", 3e6), ("USD 5 bln", 5e9), ("5 млн ₽", 5e6), ("2,5 tỷ ₫", 2.5e9), ("¥1億2,541万6,877", 125_416_877), ("¥5万3千", 53_000), ("₩3천만", 3e7), ("¥300百万", 3e8),
        ("$(4.5) million", -4.5e6), ("($4.5M)", -4.5e6), ("-$1.2B", -1.2e9), ("5,- €", 5), ("CHF 49.–", 49), ("$.99", 0.99), ("1.234 €", 1234), ("0,125 €", 0.125),
    ],
)  # fmt: skip
def test_words_and_letters_that_multiply(text, expected):
    for kind in ("number", "currency"):
        assert read("sum_2023", text, kind) == (pytest.approx(expected), set())


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("size", "120 m²", 120), ("living_area", "85,5 m2", 85.5), ("height", "8,849 m", 8849), ("height", "2.5m", 2.5), ("item_weight", "24t", 24), ("weight", "3.5 t", 3.5), ("speed", "12 m/s", 12), ("width", "5 MM", 5), ("color_temperature", "2700K", 2700), ("depth", "10,994 m below sea level", 10994),
        ("area", "1.2M sq ft", 1.2e6), ("population", "8.3 m", 8.3e6), ("company_size", "5K", 5000), ("fund_size", "5.2m", 5.2e6), ("volume", "52.3 m", 52.3e6), ("volume", "1.1L", 110_000), ("subscribers", "3.4M subscribers", 3.4e6), ("market_cap", "4.5 T", 4.5e12), ("eggs", "10 Bio Eier", 10),
    ],
)  # fmt: skip
def test_a_unit_is_no_million(name, text, expected):
    assert read(name, text) == (pytest.approx(expected), set())


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("review_count", "(128)", 128), ("reviews", "(1,024)", 1024), ("votes", "(2.1k)", 2100), ("rating", "(4.5)", 4.5), ("comments", "(12)", 12), ("stock", "(5)", 5), ("stock", "-5", -5), ("height", "(180)", 180), ("year", "(1999)", 1999), ("release_year", "(1999)", 1999), ("founded", "(1984)", 1984), ("runtime", "(136)", 136),
        ("net_income", "(1,204)", -1204), ("net_income", "$ (39)", -39), ("earnings_per_share", "$(0.12)", -0.12), ("fy_2023", "(1,204)", -1204), ("q4", "(12.5)", -12.5), ("tax_expense", "(5)", -5), ("segment_a", "$ (39)", -39), ("change", "+0.35 (0.18%)", 0.35),
    ],
)  # fmt: skip
def test_brackets_mean_minus_only_in_accounts(name, text, expected):
    assert read(name, text) == (pytest.approx(expected), set())


def test_an_unclear_bracket_is_reported():
    assert read("segment_a", "(1,204)") == (1204, {"suspicious"})
    assert read("change_percent", "(1.25%)") == (
        1.25,
        {"suspicious"},
    )  # often printed so beside a change with its sign


def test_a_negative_price_is_questioned_and_a_loss_is_not():
    assert read("price", "-$5.00", "currency") == (-5, {"suspicious"})
    assert read("price", "($5.00)", "currency") == (5, set())
    assert read("net_income", "-$5.00", "currency") == (-5, set())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Pro – $5", [5]), ("Pro (monthly) - $5", [5]), ("- $120,000 per year", [120_000]), ("Pay:\n- $120,000", [120_000]), ("Salary:- ₹25,000", [25_000]), ("Change: - $5", [-5]), ("- $5", [-5]), ("xyz       - $5", [5]), ("▼ $1.20", [-1.2]),
        ("iPhone 15 - $799", [799]), ("Pack of 5 ₹299", [299]), ("5 €10,50 €", [5, 10.5]), ("10 USD - 5 USD", [10, 5]), ("€5 – $10", [5, 10]), ("$5 - 3 pieces", [5]), ("Revenue in USD (2023)", []), ("a loss of $(39) and $41", [-39, 41]),
    ],
)  # fmt: skip
def test_which_number_the_sign_and_the_currency_belong_to(text, expected):
    assert [money.low for money in values.iter_money(text)] == expected


def test_the_sign_stays_in_the_text_that_is_shown():
    text = "Net income: -$5.2M (2023)"
    assert values.money_display(text, values.find_money(text)) == "-$5.2M"


def test_hostile_text_is_read_in_a_moment():
    for text in (
        "1" * 90_000,
        "123," * 22_000,
        "5 " * 45_000,
        "1e" * 45_000,
        "$ (" * 30_000,
        "5万" * 40_000,
        "5 crore 5 lakh " * 6_000,
    ):
        list(values.iter_money(text))  # the time limit of the test run would stop anything slow  # fmt: skip
