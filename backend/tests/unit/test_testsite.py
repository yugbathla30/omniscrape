"""The demo site is the ground truth for the rest of the suite, so its own promises are checked here."""

from __future__ import annotations

import gzip
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from lxml import etree
from lxml import html as lxml_html


@pytest.fixture
def web(site):
    with httpx.Client(base_url=site, timeout=10) as client:
        client.post("/_reset")
        yield client


def tree(response: httpx.Response):
    assert response.status_code == 200, response.text[:200]
    return lxml_html.fromstring(response.text)


def json_ld(page) -> list[dict]:
    return [json.loads(node.text) for node in page.xpath('//script[@type="application/ld+json"]')]


def locs(xml: bytes) -> list[str]:
    return etree.fromstring(xml).xpath("//*[local-name()='loc']/text()")


SECTIONS = ["/jobs", "/products", "/blog", "/spa", "/infinite", "/tables", "/docs/", "/gallery"]


def test_home_links_to_every_section_and_describes_the_organization(web, site):
    page = tree(web.get("/"))
    links = page.xpath("//a/@href")
    assert set(SECTIONS) <= set(links)
    assert page.xpath('//meta[@property="og:title"]/@content')
    assert json_ld(page)[0]["@type"] == "Organization"
    assert page.xpath('//link[@rel="canonical"]/@href') == [f"{site}/"]


def test_every_local_link_on_the_main_pages_works(web):
    expected_failures = {"/status/404": 404, "/ratelimited": 429, "/flaky?key=home&fail=2": 503}
    seen = {}
    for path in ["/", *SECTIONS, "/jobs/1", "/products/1", "/blog/tool-library-opens"]:
        page = tree(web.get(path))
        for link in page.xpath("//a/@href | //img/@src | //link[@rel='stylesheet']/@href"):
            if link.startswith("/") and link not in seen:
                seen[link] = web.get(link).status_code
    broken = {
        link: status for link, status in seen.items() if status not in (200, 302, expected_failures.get(link))
    }
    assert not broken
    assert len(seen) > 60


def test_robots_and_sitemaps(web, site):
    robots = web.get("/robots.txt").text
    assert "Disallow: /private/" in robots
    assert f"Sitemap: {site}/sitemap.xml" in robots
    assert "crawl-delay" not in robots.lower()
    children = locs(web.get("/sitemap.xml").content)
    assert len(children) == 2
    assert children[1].endswith(".gz")
    items = locs(gzip.decompress(web.get(children[1]).content))
    pages = locs(web.get(children[0]).content)
    assert len(items) == len(set(items)) == 25 + 12 + 8
    assert all(url.startswith(site) for url in items + pages)
    assert not any("/private/" in url for url in items + pages)


def test_jobs_are_paginated_and_consistent_with_their_detail_pages(web):
    cards, path = [], "/jobs"
    pages = 0
    while path:
        page = tree(web.get(path))
        cards += page.xpath('//article[contains(@class,"job-card")]')
        pages += 1
        following = page.xpath('//a[@rel="next"]/@href')
        assert following == page.xpath('//link[@rel="next"]/@href')
        path = following[0] if following else None
    assert (pages, len(cards)) == (3, 25)
    with_salary = [card for card in cards if card.xpath('.//*[@class="job-card__salary"]')]
    assert 0 < len(with_salary) < 25
    for card in cards[:3]:
        detail = tree(web.get(card.xpath(".//h2/a/@href")[0]))
        posting = json_ld(detail)[0]
        assert posting["@type"] == "JobPosting"
        assert posting["title"] == card.xpath("string(.//h2)").strip() == detail.xpath("string(//h1)")
        assert posting["hiringOrganization"]["name"] == card.xpath('string(.//*[@class="job-card__company"])')
        assert re.search(r"\d\+ years", detail.xpath('string(//li[@class="experience"])'))
        assert detail.xpath('//a[contains(@class,"apply-link")]/@href')[0].startswith("https://careers.")
    assert (
        web.get("/jobs?page=4").status_code
        == web.get("/jobs?page=x").status_code
        == web.get("/jobs/26").status_code
        == 404
    )


def test_products_have_microdata_and_reviews(web):
    listing = tree(web.get("/products"))
    assert len(listing.xpath('//div[@class="product-tile"]')) == 12
    page = tree(web.get("/products/3"))
    product = page.xpath('//*[@itemtype="https://schema.org/Product"]')[0]
    assert product.xpath('string(.//h1[@itemprop="name"])') == "Sailcloth Tote"
    assert product.xpath('.//*[@itemprop="price"]/@content') == ["38.00"]
    reviews = product.xpath('.//*[@itemprop="review"]')
    assert len(reviews) == int(product.xpath('string(.//*[@itemprop="reviewCount"])')) == 5


def test_blog_has_comments_a_near_duplicate_and_a_foreign_canonical(web, site):
    listing = tree(web.get("/blog"))
    assert len(listing.xpath("//article")) == 7
    first = tree(web.get("/blog/harbour-lights-night"))
    second = tree(web.get("/blog/harbour-lights-night-updated"))
    assert len(first.xpath('//li[contains(@class,"comment")]')) == 3
    a, b = (set(p.xpath("string(//article)").split()) for p in (first, second))
    assert a != b
    assert len(a & b) / len(a | b) > 0.9
    copy = tree(web.get("/blog/tool-library-opens-print"))
    assert copy.xpath('//link[@rel="canonical"]/@href') == [f"{site}/blog/tool-library-opens"]


def test_tables_include_spans(web):
    page = tree(web.get("/tables"))
    assert len(page.xpath('//table[@id="berth-fees"]/tbody/tr')) == 4
    assert page.xpath('//table[@id="ferry-times"]//*[@rowspan]')
    assert page.xpath('//table[@id="ferry-times"]//*[@colspan]')


def test_script_driven_pages_are_empty_without_javascript(web):
    spa = web.get("/spa").text
    assert '<div id="root"></div>' in spa
    assert "/api/v1/listings?page=" in spa
    infinite = web.get("/infinite").text
    assert "/api/v1/feed?cursor=" in infinite
    assert "Bosun" not in infinite


def test_page_number_api(web):
    first = web.get("/api/v1/listings").json()
    assert (first["page"], first["total"], first["total_pages"]) == (1, 24, 3)
    ids = {item["id"] for n in (1, 2, 3) for item in web.get(f"/api/v1/listings?page={n}").json()["results"]}
    assert len(ids) == 24
    assert web.get("/api/v1/listings?page=4").json()["results"] == []
    assert web.get("/api/v1/listings?page=zero").status_code == 400


def test_cursor_api_ends_after_sixty_items(web):
    found, cursor = [], ""
    while cursor is not None:
        data = web.get("/api/v1/feed", params={"cursor": cursor}).json()
        found += [item["id"] for item in data["items"]]
        cursor = data["next_cursor"]
        assert data["has_more"] == (cursor is not None)
    assert len(found) == len(set(found)) == 60
    assert web.get("/api/v1/feed?cursor=nonsense").status_code == 400


def test_xml_rss_and_openapi(web):
    catalog = etree.fromstring(web.get("/api/v1/catalog.xml").content)
    assert len(catalog.findall("product")) == 12
    rss = web.get("/feed.xml")
    assert rss.headers["content-type"].startswith("application/rss+xml")
    assert len(etree.fromstring(rss.content).findall("channel/item")) == 7
    spec = web.get("/openapi.json").json()
    assert spec["openapi"].startswith("3.")
    assert {"/api/v1/listings", "/api/v1/feed", "/api/v1/catalog.xml", "/api/secure/orders"} == set(
        spec["paths"]
    )


def test_secure_api_needs_the_token(web):
    denied = web.get("/api/secure/orders")
    assert denied.status_code == 401
    assert denied.headers["www-authenticate"].startswith("Bearer")
    assert web.get("/api/secure/orders", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert (
        len(web.get("/api/secure/orders", headers={"Authorization": "Bearer demo-token"}).json()["orders"])
        == 6
    )


def test_documents_open_with_the_usual_libraries(web):
    import pdfplumber
    from docx import Document
    from openpyxl import load_workbook
    from pptx import Presentation

    files = {
        link: web.get(link) for link in tree(web.get("/docs/")).xpath('//ul[@class="file-list"]//a/@href')
    }
    assert {link.rsplit(".", 1)[1] for link in files} == {"pdf", "csv", "xlsx", "docx", "pptx", "txt", "md"}
    with pdfplumber.open(io.BytesIO(files["/docs/report.pdf"].content)) as pdf:
        assert pdf.metadata["Title"] == "Flood repair report"
        assert "depth of 11 cm" in pdf.pages[0].extract_text()
        assert pdf.pages[0].extract_tables()[0][1] == ["Timber floor, print room", "Building", "14,200"]
        assert len(pdf.pages) == 2
    book = load_workbook(io.BytesIO(files["/docs/workbook.xlsx"].content))
    assert book.sheetnames == ["Visitors", "Berth fees"]
    assert Document(io.BytesIO(files["/docs/brief.docx"].content)).tables[0].cell(1, 0).text == "Design"
    assert len(Presentation(io.BytesIO(files["/docs/slides.pptx"].content)).slides) == 3


def test_documents_have_the_same_bytes_after_a_restart():
    from testsite import files

    before = {name: files.document(name)[1] for name in files.DOCUMENTS} | {
        name: files.media(name)[1] for name in files.MEDIA
    }
    files.document.cache_clear()
    files.media.cache_clear()
    after = {name: files.document(name)[1] for name in files.DOCUMENTS} | {
        name: files.media(name)[1] for name in files.MEDIA
    }
    assert before == after


def test_gallery_media_is_real(web):
    from mutagen.mp3 import MP3
    from mutagen.mp4 import MP4
    from PIL import Image

    page = tree(web.get("/gallery"))
    assert all(alt for alt in page.xpath("//figure/img/@alt"))
    assert page.xpath('//video//track[@kind="captions"]/@src') == ["/media/harbour-tour.en.vtt"]
    assert web.get("/media/harbour-tour.en.vtt").text.startswith("WEBVTT")
    photo = Image.open(io.BytesIO(web.get("/media/harbour-dawn.jpg").content))
    assert photo.size == (960, 540)
    assert photo.getexif()[0x0110] == "TC-1"
    song = MP3(io.BytesIO(web.get("/media/shop-radio-12.mp3").content))
    assert song.tags["TIT2"] == "Shop Radio, episode 12"
    assert song.info.length == pytest.approx(3, abs=0.1)
    film = MP4(io.BytesIO(web.get("/media/harbour-tour.mp4").content))
    assert film.info.length == pytest.approx(2, abs=0.1)


def test_byte_ranges(web):
    whole = web.get("/media/logo.png").content
    part = web.get("/media/logo.png", headers={"Range": "bytes=0-99"})
    assert (part.status_code, part.content) == (206, whole[:100])
    assert part.headers["content-range"] == f"bytes 0-99/{len(whole)}"
    assert web.get("/media/logo.png", headers={"Range": "bytes=-10"}).content == whole[-10:]
    assert web.get("/media/logo.png", headers={"Range": f"bytes={len(whole)}-"}).status_code == 416


def test_conditional_requests_and_edits(web):
    first = web.get("/jobs/3")
    etag = {"If-None-Match": first.headers["etag"]}
    assert web.get("/jobs/3", headers=etag).status_code == 304
    web.post("/_edit?path=/jobs/3")
    changed = web.get("/jobs/3", headers=etag)
    assert changed.status_code == 200
    assert "revision 1" in changed.text
    web.post("/_reset")
    assert web.get("/jobs/3", headers=etag).status_code == 304


def test_flaky_recovers_per_key(web):
    assert [web.get("/flaky?key=a&fail=2").status_code for _ in range(4)] == [503, 503, 200, 200]
    assert web.get("/flaky?key=b&fail=1").status_code == 503
    assert web.get("/flaky?key=c&fail=0").status_code == 200


def test_ratelimited_alternates(web):
    first, second, third = (web.get("/ratelimited") for _ in range(3))
    assert [first.status_code, second.status_code, third.status_code] == [429, 200, 429]
    assert first.headers["retry-after"] == "1"


def test_status_slow_and_redirect(web):
    for code in (200, 204, 403, 410, 500, 503):
        assert web.get(f"/status/{code}").status_code == code
    started = time.monotonic()
    web.get("/slow?ms=150")
    assert time.monotonic() - started >= 0.15
    away = web.get("/redirect", params={"to": "http://169.254.169.254/latest/meta-data/"})
    assert (away.status_code, away.headers["location"]) == (302, "http://169.254.169.254/latest/meta-data/")


def test_restricted_pages_look_restricted(web):
    assert "g-recaptcha" in web.get("/captcha").text
    assert tree(web.get("/login-wall")).xpath('//input[@type="password"]')
    paywall = tree(web.get("/paywall"))
    assert json_ld(paywall)[0]["isAccessibleForFree"] is False
    assert paywall.xpath('//*[contains(@class,"paywall")]')


def test_stats_record_hits_times_and_concurrency(web):
    web.get("/private/secret")
    web.get("/jobs?page=2", headers={"User-Agent": "test-agent"})
    web.get("/jobs")
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(lambda _: web.get("/slow?ms=250"), range(5)))
    stats = web.get("/_stats").json()
    assert stats["hits"] == {"/private/secret": 1, "/jobs": 2, "/slow": 5}
    assert stats["total"] == 8
    assert stats["max_concurrency"] == 5
    assert stats["active"] == 0
    times = stats["timestamps"]["/jobs"]
    assert times == sorted(times)
    assert times[1] <= stats["now"]
    entry = next(r for r in stats["requests"] if r["path"] == "/jobs")
    assert (entry["query"], entry["user_agent"], entry["status"]) == ("page=2", "test-agent", 200)
    web.post("/_reset")
    empty = web.get("/_stats").json()
    assert (empty["total"], empty["hits"], empty["max_concurrency"]) == (0, {}, 0)
