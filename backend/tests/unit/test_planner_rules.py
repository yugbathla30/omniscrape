"""The rules planner: what people type, and exactly what they get."""

from __future__ import annotations

import time
from dataclasses import dataclass

import pytest

from omniscrape.contracts import JobConfig, SchemaSpec, Signal, SiteProfile
from omniscrape.enums import BotType, FieldType
from omniscrape.planner.parser import parse_instruction
from omniscrape.planner.rules import plan_with_rules
from omniscrape.planner.text import correct_word
from omniscrape.planner.vocabulary import infer_type, plural, singular

CONFIG = JobConfig(start_urls=["https://example.com"])
SPEC_EXAMPLE = (
    "Find all publicly listed software engineering job openings on this website. Extract job title, company, location, "
    "salary if available, experience requirements, and application URL."
)


@dataclass
class Case:
    text: str
    entity: str | None
    fields: str  # "name!# price:currency": ! required, # identity, text unless a type is given
    types: str
    warns: str = ""  # quoted conditions or other words that must appear in the warnings, separated by |


def notation(schema: SchemaSpec | None) -> str:
    if schema is None:
        return ""
    return " ".join(
        f.name
        + ("!" if f.required else "")
        + ("#" if f.identity else "")
        + (f":{f.type}" if f.type is not FieldType.TEXT else "")
        for f in schema.fields
    )


CASES = [
    # The example from the specification
    Case(SPEC_EXAMPLE, "job_opening", "job_title!# company# location# salary:currency experience_requirements application_url:url", "custom", '"software engineering"'),
    # Fields before the record
    Case("name, price and rating of every product", "product", "name!# price:currency rating:number", "custom"),
    Case("Get the title and date of all press releases since 2024", "article", "title!# date:date", "custom articles", '"since 2024"'),
    Case("company names, websites and contact details of all exhibitors", "company", "company_name!# website#:url email:email phone:phone address", "custom"),
    Case("Give me the names and prices of all dishes on the menu", "menu_item", "name!# price:currency", "custom"),
    Case("Extract GPU name, memory size, TDP and launch price for each graphics card", "graphics_card", "gpu_name!# memory_size tdp launch_price:currency", "custom"),
    Case("please scrape all the phone numbers, emails and addresses of dentists in Chicago", "person", "name# phone:phone email:email address", "custom", '"in Chicago"'),
    Case("Get the names of all countries with their capital and population", "country", "name!# capital population:number", "custom"),
    # A code already tells the records apart, so no name is added
    Case("Get symbol, sector and headquarters for every company", "company", "symbol!# sector headquarters", "custom"),
    # The record before its fields
    Case("scrape the articles with author and date", "article", "title# author date:date", "custom articles"),
    Case("all castles with name, height and year built", "castle", "name!# height year_built:number", "custom"),
    Case("list of universities with ranking, country and tuition fees", "university", "name# ranking country tuition_fee:currency", "custom"),
    Case("Extract product details including name, price, SKU, brand", "product", "name!# price:currency sku brand#", "custom"),
    Case("books and their authors", "book", "title# authors:list", "custom"),
    Case("Find all restaurants, their addresses, cuisine types, and average price per person", "restaurant", "name# address# cuisine_type average_price_per_person:currency", "custom"),
    Case("Get every laptop's price and model", "product", "name# price:currency model", "custom"),
    Case("Find government contracts (title, agency, value, closing date)", "government_contract", "title!# agency value closing_date:date", "custom"),
    Case("scrape reviews: reviewer name, rating, review text, date", "review", "reviewer_name rating:number text!# date:date", "custom comments"),
    # One record at a time
    Case("For each hotel, extract the name, address, price per night, star rating and amenities.", "hotel", "name!# address# price_per_night:currency rating:number amenities:list", "custom"),
    Case("For every job posting get: title, team, office, remote or onsite, apply link", "job_opening", "title!# team office# remote:boolean application_url:url", "custom"),
    Case("I want to know how much each course costs and who teaches it", "course", "title# price:currency instructor#", "custom"),
    Case("How many employees does each company have?", "company", "name# number_of_employees:number", "custom"),
    Case("What is the price of each room and how many beds does it have?", "room", "name# price:currency number_of_beds:number", "custom"),
    # Lists without a record
    Case("job titles and salaries", "job_opening", "job_title!# salary:currency", "custom"),
    Case("title; url; published_at; readingTime", "item", "title!# url:url published_at:date reading_time", "custom"),
    Case("Product name | Price | Rating", "product", "product_name!# price:currency rating:number", "custom"),
    Case("product: name price image", "product", "name!# price:currency image:image", "custom"),
    Case("product title/name, price/cost, image/photo and category", "product", "product_title!# price:currency image:image category", "custom"),
    Case("collect all headlines", "article", "headline!#", "custom articles"),
    Case("Just the prices please", "product", "name# price:currency", "custom"),
    # Bullets
    Case("I need the following for each product:\n- Name\n- Price (must have)\n- Rating, if available\n- Image URL\n- Description: short text under the title", "product", "name!# price!:currency rating:number image_url:image description", "custom"),
    Case("Extract the following fields from each listing:\ntitle\nprice\nlocation\nnumber of bedrooms\ncontact phone", "listing", "title!# price:currency location number_of_bedrooms:number contact_phone:phone", "custom"),
    Case("1. Go to the careers page\n2. Collect every open position with department and link to apply", "job_opening", "job_title# department application_url:url", "custom"),
    Case("Collect:\n* images\n* PDFs", None, "", "media documents"),
    # Types and requirements in the text
    Case("Extract: product name, price (number), in stock (boolean), tags (list)", "product", "product_name!# price:number in_stock:boolean tags:list", "custom"),
    Case("return job title as text, salary as number, posted date as date", "job_opening", "job_title!# salary:number posted_date:date", "custom"),
    Case("Every record must have a title and a price. Extract title, price, sku of all products.", "product", "title!# price!:currency sku", "custom"),
    Case("Extract the price. Name is required and price is optional.", "product", "price:currency name!#", "custom"),
    Case("Get each book's title, author and price; rating is optional", "book", "title!# author# price:currency rating:number", "custom"),
    Case("Skip products without a price", "product", "name# price!:currency", "custom"),
    # "open" as a price, not as a verb or as in "open jobs"
    Case("Get date, open, high, low, close and volume of every row.", "item", "date#:date open:number high:number low:number close:number volume:number", "custom"),
    Case("Get date, open, high, low, close from the table", "item", "date#:date open:number high:number low:number close:number", "custom tables"),
    Case("Get the open, high, low and close price for every date", "item", "date#:date open:number high:number low:number close:number", "custom"),
    Case("Get last, open, high/low and previous close of each stock", "stock", "name# last:number open:number high:number low:number previous_close:number", "custom"),
    Case("Extract the daily OHLC data with volume", "item", "date#:date open:number high:number low:number close:number volume:number", "custom"),
    Case("Get strike, open interest, volume and ltp of every option", "option", "name# strike:number open_interest:number volume:number ltp:number", "custom"),
    Case("Get high, low and last for every index", "index", "name# high:number low:number last:number", "custom"),
    Case("Get name, open time and close time of every store", "store", "name!# open_time close_time", "custom"),
    Case("Find all open jobs with title and location", "job_opening", "title!# location#", "custom"),
    Case("Open each listing and get its title, price and volume", "listing", "title!# price:currency volume", "custom"),
    Case("Get product names, prices, and whether it's in stock. Save it as CSV.", "product", "product_name!# price:currency in_stock:boolean", "custom"),
    # Things to leave out
    Case("Extract title, price, description but not the images", "product", "title!# price:currency description", "custom"),
    Case("I don't need the salary. Get job title, company, location, salary.", "job_opening", "job_title!# company# location#", "custom"),
    Case("scrape all blog posts, but ignore comments and sidebar", None, "", "articles"),
    Case("Get names and emails of staff but not their phone numbers", "person", "name!# email:email", "custom"),
    # Conditions the crawler can't apply. The value to filter by is added.
    Case("products under $50 with name and rating", "product", "name!# rating:number price:currency", "custom", '"under $50"'),
    Case("Can you please give me a list of all restaurants in Paris with their phone numbers?", "restaurant", "name# phone:phone address#", "custom", '"in Paris"'),
    Case("apartments for rent in Munich under 1500 euros, with address, rent, size and rooms", "property", "title# address# rent:currency size rooms:number", "custom", '"under 1500 euros"|"in Munich"'),
    Case("news articles about climate change published in the last week with headline and author", "article", "headline!# author published_date:date", "custom articles", '"climate change"|"published in the last week"'),
    Case("I want job listings that are remote and pay over $100k, with title, company, salary", "job_opening", "title!# company# salary:currency", "custom", '"that are remote"|"pay over $100k"'),
    Case("all real estate listings with 3+ bedrooms: price, address, square footage", "property", "title# price:currency address# square_footage:number", "custom", '"with 3+ bedrooms"'),
    Case("the top 10 movies with rating and release year, sorted by rating", "movie", "title# rating:number release_year:number", "custom", "top 10|Sort the results"),
    Case("Get all laptops from the electronics category with name, price, and specs", "product", "name!# price:currency specs:list", "custom", '"electronics"'),
    # Typos and shouting
    Case("extrct titel, sallary and compnay from evry job", "job_opening", "title!# salary:currency company#", "custom"),
    Case("GET ALL PRODCUT NAMES AND PRCES", "product", "product_name!# price:currency", "custom"),
    # Other kinds of content
    Case("get me all emails and phone numbers", "contact", "email#:email phone#:phone", "custom"),
    Case("page titles and meta descriptions", "page", "page_title!# meta_description", "custom"),
    Case("links", "link", "text url!#:url", "custom"),
    Case("download all PDFs", None, "", "documents"),
    Case("collect images with alt text", None, "", "media"),
    Case("photos with photographer and price", "photo", "image!#:image photographer price:currency", "custom media"),
    Case("Collect all videos with title, duration and view count", "video_entry", "title!# duration view_count:number", "custom media"),
    Case("table of exchange rates", None, "", "tables", '"exchange rates"'),
    Case("Extract the table of top companies with columns rank, name, revenue", "company", "rank:number name!# revenue:currency", "custom tables"),
    Case("pull all tables into excel", None, "", "tables"),
    Case("get json-ld and opengraph metadata", None, "", "structured"),
    Case("Fetch all products from the JSON API at /api/v1/products with id, name and price", "product", "id name!# price:currency", "custom api"),
    Case("rss feed", None, "", "api"),
    Case("images, videos and PDFs", None, "", "media documents"),
    Case("Find the latest news", None, "", "articles"),
    Case("Get all blog posts and their comments", None, "", "articles comments"),
    Case("customer reviews with star rating of at least 4 stars", None, "", "comments", "at least 4 stars"),
    Case("All products with their images, prices and reviews", "product", "name# images:list price:currency", "custom comments"),
    Case("Extract all the text", None, "", "articles"),
    # Short or vague
    Case("Find me jobs", "job_opening", "job_title!# company# location# salary:currency posted_date:date application_url:url", "custom", "No fields were named"),
    Case("Find jobs only in Berlin", "job_opening", "job_title!# company# location# salary:currency posted_date:date application_url:url", "custom", '"only in Berlin"'),
    Case("Collect jobs and events", "job_opening", "job_title!# company# location# salary:currency posted_date:date application_url:url", "custom", "events were left out"),
    Case("everything", None, "", "articles tables structured comments media documents"),
    Case("scrape this website", None, "", "articles tables structured comments media documents"),
    Case("asdf qwer", None, "", "articles tables structured", "found nothing they recognize"),
    Case("Extrahiere alle Produkte mit Preis", None, "", "articles tables structured", "in English"),
]  # fmt: skip


@pytest.mark.parametrize("case", CASES, ids=[c.text[:50].replace("\n", " ") for c in CASES])
def test_instructions(case: Case):
    plan = plan_with_rules(case.text, CONFIG)
    schema = plan.extraction_schema
    assert (schema.entity if schema else None) == case.entity
    assert notation(schema) == case.fields
    assert set(plan.data_types) == set(case.types.split())
    warnings = " ".join(plan.warnings)
    for expected in filter(None, case.warns.split("|")):
        assert expected in warnings
    if not case.warns:
        assert plan.warnings == []
    assert plan.planner == "rules"
    assert plan.bot_types[0] is BotType.DISCOVERY
    assert plan.bot_types[-1] is BotType.VALIDATION
    for sentence in (plan.summary, *plan.steps, *plan.warnings):
        assert sentence[0].isupper() or sentence[0] == '"'
        assert sentence.endswith(".")


# ------------------------------------------------------------------ the example in full


def test_the_specification_example_in_full():
    plan = plan_with_rules(SPEC_EXAMPLE, CONFIG)
    assert set(plan.url_hints) >= {
        "job",
        "jobs",
        "career",
        "careers",
        "opening",
        "position",
        "vacancies",
        "engineering",
        "software",
    }
    assert plan.bot_types == [BotType.DISCOVERY, BotType.STRUCTURED_DATA, BotType.VALIDATION]
    assert (
        plan.summary
        == "Collect job openings with job title, company, location, salary, experience requirements and application URL."
    )
    assert plan.steps == [
        "Start at example.com and follow links, starting with the ones that look like job openings.",
        "Extract job title, company, location, salary (if available), experience requirements and application URL from each job opening.",
        "Read structured data embedded in the pages, such as JSON-LD.",
        "Clean up the values, check required fields and mark duplicates.",
        "Stop after 100 pages at the latest.",
    ]
    assert plan.warnings == [
        'Records aren\'t filtered during a crawl, so this condition is not applied: "software engineering". Filter the results afterwards.'
    ]


def test_descriptions_and_hints_come_from_the_text():
    plan = plan_with_rules(
        "From the careers page:\n- Salary: yearly, before tax\n- Price (including VAT)", CONFIG
    )
    notes = {f.name: f.description for f in plan.extraction_schema.fields}
    assert (notes["salary"], notes["price"]) == ("yearly, before tax", "including VAT")
    assert "careers" in plan.url_hints


def test_page_fields_have_working_selectors():
    fields = {
        f.name: f
        for f in plan_with_rules(
            "meta title, meta description and h1 of every page", CONFIG
        ).extraction_schema.fields
    }
    assert fields["page_title"].selector == "title"
    assert (fields["meta_description"].selector, fields["meta_description"].attribute) == (
        'meta[name="description"]',
        "content",
    )
    assert fields["h1"].selector == "h1"


def test_addresses_in_the_text():
    plan = plan_with_rules("Scrape https://books.toscrape.com/catalogue/ for book titles and prices", CONFIG)
    assert notation(plan.extraction_schema) == "book_title!# price:currency"
    assert "catalogue" in plan.url_hints
    assert any("books.toscrape.com, which isn't a start address" in w for w in plan.warnings)
    same = JobConfig(start_urls=["https://books.toscrape.com/"])
    assert (
        plan_with_rules("Scrape https://books.toscrape.com/ for book titles and prices", same).warnings == []
    )


# ------------------------------------------------------------------ the site and the person's choices


def profile(*traits: str, **values) -> SiteProfile:
    signals = {name: Signal(detected=True, confidence=0.9) for name in traits}
    return SiteProfile(
        url="https://example.com/",
        final_url="https://example.com/",
        domain="example.com",
        traits=signals,
        **values,
    )


@pytest.mark.parametrize(
    ("traits", "bots"),
    [
        ((), "discovery structured_data validation"),
        (("static_html", "paginated"), "discovery structured_data validation"),
        (("javascript_heavy",), "discovery browser structured_data validation"),
        (("single_page_app", "api_backed"), "discovery browser api structured_data validation"),
        (("infinite_scroll",), "discovery browser structured_data validation"),
    ],
)
def test_bots_follow_the_site(traits: tuple[str, ...], bots: str):
    assert [str(b) for b in plan_with_rules(SPEC_EXAMPLE, CONFIG, profile(*traits)).bot_types] == bots.split()


def test_weak_signals_do_not_change_the_bots():
    weak = profile()
    weak.traits["javascript_heavy"] = Signal(detected=True, confidence=0.2)
    weak.traits["api_backed"] = Signal(detected=False, confidence=0.9)
    assert plan_with_rules("tables", CONFIG, weak).bot_types == [BotType.DISCOVERY, BotType.VALIDATION]


@pytest.mark.parametrize(
    ("site", "types", "bots"),
    [
        (None, "articles tables structured", "discovery structured_data validation"),
        (profile("static_html"), "articles tables", "discovery validation"),
        (
            profile("structured_data", "documents"),
            "articles tables structured documents",
            "discovery document structured_data validation",
        ),
        (profile("single_page_app", "api_backed"), "articles tables api", "discovery browser api validation"),
    ],
)
def test_no_instruction_goes_by_the_site(site: SiteProfile | None, types: str, bots: str):
    plan = plan_with_rules("  ", CONFIG, site)
    assert plan.data_types == types.split()
    assert [str(b) for b in plan.bot_types] == bots.split()
    assert plan.warnings == []


def test_no_instruction_uses_the_record_type_the_page_declares():
    from omniscrape.contracts import PageDocument

    page = PageDocument(
        "https://example.com/",
        '<script type="application/ld+json">{"@type": "Product", "name": "Lamp"}</script>',
    )
    plan = plan_with_rules("", CONFIG, profile("structured_data"), page)
    assert plan.extraction_schema.entity == "product"
    assert "custom" in plan.data_types


def test_documents_on_the_site_are_mentioned_but_not_collected_unasked():
    plan = plan_with_rules(SPEC_EXAMPLE, CONFIG, profile("documents"))
    assert BotType.DOCUMENT not in plan.bot_types
    assert any("links to documents such as PDFs" in w for w in plan.warnings)


def test_chosen_bots_win_with_a_warning_when_they_cannot_work():
    config = JobConfig(start_urls=["https://example.com"], bot_types=["discovery", "validation"])
    plan = plan_with_rules("download all PDFs and images", config, profile("single_page_app"))
    assert plan.bot_types == [BotType.DISCOVERY, BotType.VALIDATION]
    warnings = " ".join(plan.warnings)
    assert "the Browser bot isn't selected" in warnings
    assert "Documents can't be collected without the Document bot." in warnings
    assert "Media can't be collected without the Media bot." in warnings


def test_missing_discovery_and_validation_are_pointed_out():
    config = JobConfig(start_urls=["https://example.com"], bot_types=["browser"])
    warnings = " ".join(plan_with_rules("products with price", config).warnings)
    assert "links to other pages aren't followed" in warnings
    assert "aren't checked, cleaned up or compared for duplicates" in warnings


def test_rendering_turned_off_on_a_javascript_site():
    config = JobConfig(start_urls=["https://example.com"], render="never")
    plan = plan_with_rules("products", config, profile("javascript_heavy", render_required=True))
    assert BotType.BROWSER not in plan.bot_types
    assert any("rendering is turned off" in w for w in plan.warnings)


def test_choosing_a_bot_adds_its_data():
    config = JobConfig(start_urls=["https://example.com"], bot_types=["discovery", "document", "validation"])
    assert plan_with_rules("products with name and price", config).data_types == ["custom", "documents"]


def test_chosen_data_types_win():
    config = JobConfig(start_urls=["https://example.com"], data_types=["tables"])
    plan = plan_with_rules("products with name and price", config)
    assert (plan.data_types, plan.extraction_schema) == (["tables"], None)
    assert any("custom data isn't selected" in w for w in plan.warnings)
    empty = plan_with_rules("", JobConfig(start_urls=["https://example.com"], data_types=["custom"]))
    assert any("Custom data needs fields" in w for w in empty.warnings)


def test_a_schema_of_ones_own_wins():
    own = SchemaSpec(entity="lamp", fields=[{"name": "watts", "type": "number"}])
    config = JobConfig(start_urls=["https://example.com"], extraction_schema=own)
    plan = plan_with_rules(SPEC_EXAMPLE, config)
    assert plan.extraction_schema == own
    assert plan.data_types == ["custom"]
    assert plan_with_rules("", config).data_types == ["custom"]
    assert "documents" in plan_with_rules("also download the PDFs", config).data_types


def test_single_pages():
    config = JobConfig(start_urls=["https://www.example.com/a"], follow_links=False)
    assert (
        plan_with_rules("products", config).steps[0]
        == "Read the start page on example.com without following links."
    )


# ------------------------------------------------------------------ building blocks


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("price", "currency"), ("salary_range", "currency"), ("price_per_night", "currency"), ("price_currency", "text"), ("contract_value", "currency"),
        ("rating", "number"), ("review_count", "number"), ("number_of_pages", "number"), ("year_built", "number"), ("isbn", "text"),
        ("posted_date", "date"), ("published_at", "date"), ("last_updated", "date"), ("deadline", "date"), ("reading_time", "text"),
        ("application_url", "url"), ("company_website", "url"), ("link", "url"), ("image_url", "image"), ("logo", "image"), ("image_alt_text", "text"),
        ("contact_email", "email"), ("phone", "phone"), ("agent_phone", "phone"), ("tags", "list"), ("ingredients", "list"),
        ("in_stock", "boolean"), ("is_remote", "boolean"), ("availability", "text"), ("location", "text"), ("job_title", "text"),
    ],
)  # fmt: skip
def test_types_from_names(name: str, kind: str):
    assert infer_type(name) == kind


@pytest.mark.parametrize(
    ("one", "many"),
    [("job", "jobs"), ("company", "companies"), ("box", "boxes"), ("match", "matches"), ("person", "people"), ("movie", "movies"), ("address", "addresses"), ("news", "news"), ("house", "houses"), ("FAQ", "FAQs")],
)  # fmt: skip
def test_plurals(one: str, many: str):
    assert plural(one) == many
    assert singular(many.lower()) == one.lower()


@pytest.mark.parametrize(("typed", "meant"), [("sallary", "salary"), ("titel", "title"), ("compnay", "company"), ("prodcuts", "products"), ("descripton", "description"), ("emial", "email")])  # fmt: skip
def test_typos_are_corrected(typed: str, meant: str):
    assert correct_word(typed) == meant


@pytest.mark.parametrize(
    "word",
    [
        "berlin",
        "photographer",
        "states",
        "prince",
        "teaches",
        "lighthouse",
        "python",
        "form",
        "course",
        "source",
        "stations",
    ],
)
def test_real_words_are_left_alone(word: str):
    assert correct_word(word) == word


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n\n",
        "???",
        "(((((",
        "- \n- \n-",
        "a" * 4000,
        "名前と価格",
        "price " * 600,
        "with that only in " * 200,
        "\x00\x01",
        "for each",
        ":",
        "and, and, and",
    ],
)
def test_strange_input_never_fails(text: str):
    started = time.monotonic()
    plan = plan_with_rules(text[:4000], CONFIG)
    assert plan.data_types
    assert time.monotonic() - started < 5


def test_the_request_shows_what_was_understood():
    request = parse_instruction("Find software engineering jobs in Berlin, max 5 pages, export to csv")
    assert request.entity == "job_opening"
    assert request.topics == ["software engineering"]
    assert [(f.kind, f.text) for f in request.filters] == [("limit", "max 5 pages"), ("place", "in Berlin")]
    assert request.output_format == "csv"
