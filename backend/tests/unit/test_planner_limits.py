import pytest

from omniscrape.contracts import JobConfig
from omniscrape.planner.limits import settings_in
from omniscrape.planner.rules import plan_with_rules


@pytest.mark.parametrize(
    ("sentence", "expected"),
    [
        (
            "Find all software engineering job openings. Extract job title and salary. Crawl up to 500 pages and export the results as CSV.",
            {"max_pages": 500, "output_format": "csv", "export_on_finish": True},
        ),
        ("Get product names, max 1,200 pages, 2 levels deep", {"max_pages": 1200, "max_depth": 2}),
        ("Collect articles. No more than 2k pages. JSONL.", {"max_pages": 2000, "output_format": "jsonl", "export_on_finish": True}),
        ("Crawl 50 pages, depth 3, and get every table as Excel", {"max_pages": 50, "max_depth": 3, "output_format": "xlsx", "export_on_finish": True}),
        ("Get prices, 30 pages max", {"max_pages": 30}),
        ("Read the first 3 pages of results", {}),
        ("Books with at most 200 pages of text", {}),
        ("Get the up to 10 cheapest products", {}),
        ("Collect all job titles", {}),
        ("Save products to a PostgreSQL database", {"output_format": "postgres", "export_on_finish": True}),
        ("", {}),
    ],
)  # fmt: skip
def test_settings_in_a_sentence(sentence, expected):
    assert settings_in(sentence) == expected


def test_the_plan_says_when_the_crawl_ends():
    config = JobConfig(start_urls=["https://example.com"], max_pages=500, output_format="csv", export_on_finish=True)  # fmt: skip
    plan = plan_with_rules("Get job titles. Crawl up to 500 pages and export as CSV.", config)
    assert plan.steps[-1] == "Stop after 500 pages at the latest, then export the results as CSV."
    assert not plan.warnings
