"""Pages about one thing that are surrounded by boxes, lists and code. The markup follows package indexes on the web."""

from omniscrape.contracts import JobConfig, PageDocument
from omniscrape.extraction.pipeline import extract_content
from omniscrape.extraction.validate import is_page_of
from omniscrape.planner.rules import plan_with_rules

PAGE = """<html><head><title>Kettle · Index</title><meta name="description" content="Boils water on the command line"></head><body><main>
<h1 class="project-header__name">Kettle 2.4.0</h1>
<div class="sidebar-section"><h2>Key dates</h2><ul><li><strong>Released:</strong> <time datetime="2026-11-06T18:22:05+0000">Nov 6, 2026</time></li></ul></div>
<div class="sidebar-section"><h2>License expression</h2><div class="data-block"><p>BSD-3-Clause <br><a href="https://spdx.example">View the list</a></p></div></div>
<div class="sidebar-section"><h2>Credits</h2><p><strong>Author:</strong> <a href="mailto:a@b.example">Mara Lindqvist</a></p></div>
<div class="tab"><h2>Description</h2><p>Kettle boils water from the command line and tells you when it is done, for people who forget their tea.</p>
<pre>@software{kettle, author = "Somebody Else", version = "0.1"}</pre></div>
<div class="tab"><h2>Release history</h2>
<div class="release"><p class="release__version">2.4.0</p><p class="release__date"><time datetime="2026-11-06">Nov 6, 2026</time></p></div>
<div class="release"><p class="release__version">2.3.1</p><p class="release__date"><time datetime="2026-07-02">Jul 2, 2026</time></p></div>
<div class="release"><p class="release__version">2.3.0</p><p class="release__date"><time datetime="2026-05-12">May 12, 2026</time></p></div></div>
</main></body></html>"""


def test_one_record_with_every_field():
    config = JobConfig(start_urls=["https://index.example/"])
    plan = plan_with_rules(
        "Get every Python package with its name, version, summary, author, license and release date", config
    )
    assert plan.extraction_schema.entity == "package"
    records = extract_content(
        PageDocument(url="https://index.example/project/kettle/", html=PAGE),
        plan.extraction_schema,
        {"custom"},
    )
    assert len(records) == 1, [r.data for r in records]
    assert records[0].data == {
        "name": "Kettle 2.4.0", "version": "2.4.0", "summary": "Boils water on the command line", "author": "Mara Lindqvist",
        "license": "BSD-3-Clause", "release_date": "Nov 6, 2026",
    }  # fmt: skip


def test_a_feed_entry_and_its_page_are_the_same_thing():
    entry = {"name": "Kettle added to the index", "_url": "https://index.example/project/kettle/"}
    assert is_page_of("https://index.example/project/kettle/", entry, None)
    assert not is_page_of("https://index.example/project/teapot/", entry, None)
