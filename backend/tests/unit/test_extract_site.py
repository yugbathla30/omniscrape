"""The extractors on every page of the local test website: right records where they belong, nothing where they don't."""

import httpx
import pytest
from testsite.content import ARTICLES, JOBS, PRODUCTS, SITE_NAME

from omniscrape.contracts import FieldSpec, JobConfig, PageDocument, SchemaSpec
from omniscrape.enums import ErrorClass
from omniscrape.extraction.apis import parse_api
from omniscrape.extraction.pipeline import analyze_page, extract_content, extract_media, extract_structured
from omniscrape.extraction.validate import conflicts, dedupe_keys, merge, normalize_record
from omniscrape.net.urls import UrlScope
from omniscrape.orchestration.targets import endpoint_wanted
from omniscrape.planner.rules import plan_with_rules


def schema(entity, *fields):
    return SchemaSpec(
        entity=entity,
        fields=[
            FieldSpec(name=n, type=t, required=i == 0, identity=i < 3 and t == "text")
            for i, (n, t) in enumerate(fields)
        ],
    )


SCHEMAS = {
    "job": schema(
        "job_opening",
        ("job_title", "text"),
        ("company", "text"),
        ("location", "text"),
        ("salary", "currency"),
        ("experience_requirements", "text"),
        ("application_url", "url"),
    ),
    "product": schema(
        "product", ("name", "text"), ("price", "currency"), ("rating", "number"), ("url", "url")
    ),
    "article": schema("article", ("title", "text"), ("author", "text"), ("date", "date")),
}
PATHS = [
    "/",
    "/jobs",
    "/jobs/3",
    "/products",
    "/products/3",
    "/blog",
    "/blog/tool-library-opens",
    "/tables",
    "/docs/",
    "/gallery",
]
# What each request should find per page. Everything not listed must stay empty.
EXPECTED = {
    ("job", "/jobs"): 10, ("job", "/jobs/3"): 1,
    ("product", "/products"): 12, ("product", "/products/3"): 1,
    ("article", "/"): 7, ("article", "/blog"): 7, ("article", "/blog/tool-library-opens"): 1,
}  # fmt: skip


@pytest.fixture(scope="module")
def page(site):
    client = httpx.Client(base_url=site)
    cache = {}

    def get(path):
        if path not in cache:
            response = client.get(path)
            cache[path] = PageDocument(
                url=f"{site}{path}", html=response.text, headers=dict(response.headers)
            )
        return cache[path]

    yield get
    client.close()


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("wanted", SCHEMAS)
def test_only_what_was_asked_for(page, wanted, path):
    found = extract_content(page(path), SCHEMAS[wanted], {"custom"})
    assert len(found) == EXPECTED.get((wanted, path), 0), [r.data for r in found[:3]]
    title = SCHEMAS[wanted].fields[0].name
    assert all(r.data.get(title) for r in found)


@pytest.mark.parametrize(
    ("path", "wanted", "count"),
    [
        ("/api/v1/catalog.xml", "product", 12),
        ("/api/v1/catalog.xml", "job", 0),
        ("/feed.xml", "article", 7),
        ("/feed.xml", "job", 0),
        ("/api/v1/listings", "job", 0),
    ],
)
def test_data_about_something_else_is_ignored(site, path, wanted, count):
    response = httpx.get(f"{site}{path}")
    payload = parse_api(f"{site}{path}", response.headers["content-type"], response.content, SCHEMAS[wanted])
    assert len(payload.records) == count


def test_list_detail_and_json_ld_agree_and_merge(page, site):
    """The three places that describe one opening end up as one record with every field."""
    wanted = SCHEMAS["job"]
    card = next(
        r for r in extract_content(page("/jobs"), wanted, {"custom"}) if r.data["job_title"] == JOBS[2].title
    )
    [detail] = extract_content(page("/jobs/3"), wanted, {"custom"})
    [structured] = extract_structured(page("/jobs/3"), wanted)
    rows = []
    for draft, source in ((card, f"{site}/jobs"), (detail, f"{site}/jobs/3"), (structured, f"{site}/jobs/3")):
        data, _ = normalize_record(draft.data, wanted)
        rows.append((data, set(dedupe_keys(wanted.entity, data, wanted, source, draft.is_detail))))
    (first, keys), *others = rows
    for data, other_keys in others:
        assert keys & other_keys and not conflicts(first, data, wanted)
        first = merge(first, data)
        keys |= other_keys
    assert first["company"] == JOBS[2].company.name
    assert all(first.get(f.name) for f in wanted.fields if f.name != "salary")


def test_same_title_in_two_cities_stays_two_records():
    wanted = SCHEMAS["job"]
    berlin, london = (
        {"job_title": "Engineer", "company": "Acme", "location": city} for city in ("Berlin", "London")
    )
    assert conflicts(berlin, london, wanted)
    assert not conflicts(berlin, {"job_title": "Engineer", "company": "ACME", "location": None}, wanted)


@pytest.mark.parametrize(
    ("path", "restriction"),
    [
        ("/captcha", ErrorClass.CAPTCHA),
        ("/fortress/3", ErrorClass.CAPTCHA),
        ("/login-wall", ErrorClass.AUTH_REQUIRED),
        ("/paywall", ErrorClass.PAYWALL),
        *[(p, None) for p in PATHS],
    ],
)
def test_restrictions(page, path, restriction):
    assert analyze_page(page(path), scope_domain=lambda _: True).restriction == restriction


@pytest.mark.parametrize(
    "html",
    [
        "<header><a href='/login'>Log in</a></header><main><h1>Prices</h1><p>"
        + "Gold rose again today as traders weighed the data. " * 20
        + "</p></main>",
        "<main><h1>How CAPTCHA works</h1><p>"
        + "A CAPTCHA is a test that tells people and programs apart. " * 20
        + "</p></main>",
        "<main><h1>Contact</h1><p>"
        + "Write to us about anything. " * 20
        + "</p><form><input name=m><div class='g-recaptcha' data-size='invisible'></div></form></main>",
        "<main><h1>Our plans</h1><p>"
        + "Subscribe to support our work, or read on for free. " * 20
        + "</p></main>",
    ],
)
def test_ordinary_pages_are_not_called_restricted(html):
    doc = PageDocument(url="https://x.example/", html=f"<html><body>{html}</body></html>")
    analysis = analyze_page(doc, scope_domain=lambda _: True)
    assert analysis.restriction is None and not analysis.needs_javascript


def test_when_a_browser_is_needed(page):
    shell = PageDocument(
        url="https://x.example/",
        html='<html><body><noscript>Enable JavaScript to run this app.</noscript><div id="root"></div><script src="/static/js/main.js"></script></body></html>',
    )
    rendered = PageDocument(
        url="https://x.example/",
        html='<html><body><div id="__next"><h1>Quotes</h1><p>'
        + "Server-rendered text about the market. " * 40
        + '</p></div><script id="__NEXT_DATA__" type="application/json">{"props":{}}</script></body></html>',
    )
    assert analyze_page(shell, scope_domain=lambda _: True).needs_javascript
    assert not analyze_page(rendered, scope_domain=lambda _: True).needs_javascript
    assert analyze_page(page("/spa"), scope_domain=lambda _: True).needs_javascript
    assert analyze_page(page("/infinite"), scope_domain=lambda _: True).infinite_scroll


def test_links_pagination_tables_and_media(page):
    analysis = analyze_page(page("/jobs"), scope_domain=lambda url: "127.0.0.1" in url)
    assert any("page=2" in u for u in analysis.next_page_urls)
    kinds = {link.kind for link in analyze_page(page("/docs/"), scope_domain=lambda _: True).links}
    assert "document" in kinds
    tables = extract_content(page("/tables"), None, {"tables"})
    assert tables and all(r.record_type == "table_row" for r in tables)
    media = extract_media(page("/gallery"))
    assert {"image", "video", "audio"} <= {r.record_type for r in media}
    assert any(r.data.get("captions") for r in media if r.record_type == "video")


def test_comments_and_reviews(page):
    assert any(
        r.record_type in ("comment", "review")
        for r in extract_content(page("/products/3"), None, {"comments"})
    )


def test_hostile_markup_does_not_hurt():
    deep = "<div>" * 5000 + "x" + "</div>" * 5000
    wide = "<ul>" + "<li><a href='/x'>y</a></li>" * 20_000 + "</ul>"
    broken = "<table><tr><td rowspan=999999 colspan=999999>a<tr><th>b</table><<<>&#xFFFFFFFF;\x00\x0b"
    for html in (deep, wide, broken, "", "\x00", "<html", "é" * 100_000):
        doc = PageDocument(url="https://x.example/", html=html)
        analyze_page(doc, scope_domain=lambda _: True)
        extract_content(doc, SCHEMAS["job"], {"custom", "articles", "tables", "comments"})
        extract_structured(doc, SCHEMAS["product"])
        extract_media(doc)


EVERY_PAGE = [
    *["/", "/?lang=de", "/?lang=fr", "/jobs", "/jobs?page=2", "/jobs?page=3", "/products", "/blog", "/tables", "/spa"],
    *["/infinite", "/docs/", "/gallery", "/flaky?key=all", "/slow?ms=1", "/ratelimited"],
    *[f"/jobs/{job.id}" for job in JOBS],
    *[f"/products/{product.id}" for product in PRODUCTS],
    *[f"/blog/{article.slug}" for article in ARTICLES],
]  # fmt: skip
DATA = ["/feed.xml", "/api/v1/catalog.xml", "/api/v1/listings", "/api/v1/feed"]


@pytest.mark.parametrize(
    ("sentence", "names"),
    [
        (
            "Find all software engineering job openings. Extract job title, company, location, salary, job URL, and posting date. Export the results as CSV.",
            {job.title for job in JOBS},
        ),
        (
            "Get every product with its name, price, SKU, rating and availability. Export as XLSX.",
            {product.name for product in PRODUCTS},
        ),
        (
            "Collect blog articles with title, author, publication date and text. Max 200 pages. JSONL.",
            {article.title for article in ARTICLES},
        ),
        ("List all companies with name, website and location", {SITE_NAME}),
        ("Collect events with name, date, venue and ticket price", set()),
        ("Extract stock symbol, last price, change percent and volume for every share", set()),
    ],
)
def test_the_whole_site_gives_only_what_a_sentence_asks_for(page, site, sentence, names):
    config = JobConfig(start_urls=[f"{site}/"])
    plan = plan_with_rules(sentence, config)
    assert "structured" not in plan.data_types
    spec = plan.extraction_schema
    assert spec
    records = []
    for path in EVERY_PAGE:
        records += extract_content(page(path), spec, {"custom"}) + extract_structured(page(path), spec)
    for path in DATA:
        if not endpoint_wanted(f"{site}{path}", config, plan, UrlScope(config.start_urls)):
            continue
        response = httpx.get(f"{site}{path}")
        payload = parse_api(f"{site}{path}", response.headers["content-type"], response.content, spec)
        records += payload.records
    title = next((field.name for field in spec.fields if field.required), spec.fields[0].name)
    found = {record.data.get(title) for record in records}
    wrong = [(r.source_url, r.method, r.data) for r in records if r.data.get(title) not in names]
    assert not wrong, wrong[:4]
    assert found == names


def test_only_articles_are_read_as_articles(page):
    found = {
        p
        for p in EVERY_PAGE
        if any(r.method == "trafilatura" for r in extract_content(page(p), None, {"articles"}))
    }
    printed = "/blog/tool-library-opens-print"  # a bare copy without a date or an author
    assert found | {printed} == {f"/blog/{article.slug}" for article in ARTICLES}


def test_a_shop_number_is_not_an_isbn(page):
    books = schema("book", ("title", "text"), ("price", "currency"), ("isbn", "text"))
    assert not any(r.data.get("isbn") for r in extract_content(page("/products"), books, {"custom"}))
    html = "<h1>Tide Tables</h1><dl><dt>Price</dt><dd>£9.00</dd><dt>ISBN</dt><dd>978-0-306-40615-7</dd></dl>"
    record = extract_content(PageDocument(url="https://shop.example/b/1", html=html), books, {"custom"})[0]
    assert record.data["isbn"] == "9780306406157"
