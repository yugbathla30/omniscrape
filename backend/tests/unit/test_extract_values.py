"""Dates, yes or no, phone numbers and e-mail addresses in the notations of real pages."""

from datetime import UTC, datetime

import pytest

from omniscrape.contracts import FieldSpec, SchemaSpec
from omniscrape.extraction import values
from omniscrape.extraction.validate import normalize_record

NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)


def read(name: str, value, kind: str):
    """The value that ends up in the record, and the codes of what was reported about it."""
    wanted = SchemaSpec(entity="item", fields=[FieldSpec(name=name, type=kind)])
    data, issues = normalize_record({name: value}, wanted, now=NOW)
    return data[name], [issue["code"] for issue in issues]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1-May-24", "2024-05-01"), ("01-MAY-1998", "1998-05-01"), ("28-Dec-98", "1998-12-28"), ("28/Dec/26", "2026-12-28"), ("28/Dec/1998", "1998-12-28"), ("31-Dec-24", "2024-12-31"), ("31-Dec-24 10:15", "2024-12-31T10:15:00"), ("02 Jan 24", "2024-01-02"), ("1 May '24", "2024-05-01"), ("May 1, '24", "2024-05-01"), ("May '24", "2024-05"),
        ("05/2024", "2024-05"), ("2024/05", "2024-05"), ("Sept. 5, 2024", "2024-09-05"), ("10:30 May 1 2024", "2024-05-01"), ("5 мая 2024", "2024-05-05"), ("2024년 5월 1일", "2024-05-01"), ("20 Şubat 2024", "2024-02-20"), ("maj 2024", "2024-05"),
        ("in 3 days", "2026-12-31"), ("Closes in 2 weeks", "2027-01-11"), ("3 days ago", "2026-12-25"), ("2024-05-01T10:15:00Z", "2024-05-01T10:15:00+00:00"),
        ("Thu May 02 2024 10:15:00 GMT+0530 (India Standard Time)", "2024-05-02T10:15:00+05:30"),
    ],
)  # fmt: skip
def test_dates(text, expected):
    for name in ("date", "end_date"):  # one day is the start and the end of itself
        assert read(name, text, "date") == (expected, [])


@pytest.mark.parametrize(
    ("text", "expected", "code"),
    [
        ("May-24", "2024-05", "ambiguous_date"), ("5 May", "2026-05-05", "ambiguous_date"), ("Q3 2024", "2024-07", "approximate_date"), ("2024 Q1", "2024-01", "approximate_date"), ("2024-W12", "2024-03-18", "approximate_date"), ("Week 12, 2024", "2024-03-18", "approximate_date"),
        *((text, None, "wrong_type") for text in ("10 years", "5 minutes", "2 weeks", "3 of 10", "10-K 2024", "H1 2024", "Spring 2024", "2024", "FY2024", "Page 3 of 2024", "2024-W60")),
    ],
)  # fmt: skip
def test_what_is_no_exact_date_is_reported(text, expected, code):
    assert read("date", text, "date") == (expected, [code])


@pytest.mark.parametrize(
    ("text", "first", "last"),
    [
        ("May 1-3, 2024", "2024-05-01", "2024-05-03"), ("1–3 May 2024", "2024-05-01", "2024-05-03"), ("1. bis 3. Mai 2024", "2024-05-01", "2024-05-03"), ("1 May – 3 June 2024", "2024-05-01", "2024-06-03"), ("28 Dec – 3 Jan 2025", "2024-12-28", "2025-01-03"),
        ("Dec 28 – Jan 3, 2025", "2024-12-28", "2025-01-03"), ("28 Dec 2024 – 3 Jan 2025", "2024-12-28", "2025-01-03"), ("2024-05-01 to 2024-05-03", "2024-05-01", "2024-05-03"), ("1-May-24 to 3-May-24", "2024-05-01", "2024-05-03"), ("Jan 4-15, 2027", "2027-01-04", "2027-01-15"), ("13.05.2024 – 15.05.2024", "2024-05-13", "2024-05-15"), ("1 May 2024", "2024-05-01", "2024-05-01"),
    ],
)  # fmt: skip
def test_a_range_has_a_first_and_a_last_day(text, first, last):
    assert read("start_date", text, "date") == (first, [])
    assert read("end_date", text, "date") == (last, [])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        *((text, True) for text in ("Yes", "✓", "In stock", "Only 3 left", "auf Lager", "Available", "Remote", "Remote: yes", "Remote possible", "3 in stock", "https://schema.org/InStock")),
        *((text, False) for text in ("No", "✗", "Not available", "No longer available", "Out of stock", "0 in stock", "0 left", "No remote work", "Remote: no", "Remote: not possible", "nicht verfügbar", "Isn't available", "On-site", "https://schema.org/OutOfStock")),
        *((text, None) for text in ("Back in stock soon", "Pre-order", "Available from 5 May", "Hybrid")),
    ],
)  # fmt: skip
def test_yes_or_no(text, expected):
    assert read("in_stock", text, "boolean") == (expected, [] if expected is not None else ["wrong_type"])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("+49 (0)30 1234567", "+49301234567"), ("(+49) 30 1234567", "+49301234567"), ("tel:+1-212-555-0147", "+12125550147"), ("0044 20 7946 0958", "+442079460958"), ("(212) 555-0147 ext. 12", "2125550147"), ("2024-05-01", None), ("12", None),
    ],
)  # fmt: skip
def test_phone_numbers(text, expected):
    assert read("phone", text, "phone")[0] == expected


def test_an_address_ends_where_the_next_word_begins():
    assert read("email", "Info@Example.comPhone", "email") == ("info@example.com", [])
    assert read("email", "INFO@EXAMPLE.CO.UK", "email") == ("info@example.co.uk", [])


def test_the_whole_range_is_cut_out_of_a_sentence():
    for text in (
        "May 1-3, 2024",
        "1–3 May 2024",
        "28 Dec – 3 Jan 2025",
        "1-May-24 to 3-May-24",
        "1 May 2024 – 3 June 2024",
    ):
        found = values.find_date(sentence := f"Open to the public: {text}, every day from ten to six")
        assert sentence[found.start : found.end] == text


def test_a_number_in_front_of_a_date_and_a_german_link_are_no_dates():
    assert read("date", "Lecture 3 – 5 May 2024", "date") == ("2024-05-05", [])
    assert read("date", "Fri 3 – 5 May 2024", "date") == ("2024-05-03", [])
    assert [values.is_date(text) for text in ("Hier klicken", "Guten Morgen", "hier", "Publié hier")] == [
        False,
        False,
        True,
        True,
    ]
