"""Time the Python and Rust versions of omniscrape.net.urls on the same input, and check that they agree.

    python scripts/bench_native.py [--rounds 7]

Prints the best of several rounds. The input is generated, so the numbers say how the two compare, not what a given site costs.
"""

from __future__ import annotations

import argparse
import platform
import random
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from omniscrape.net import _urls_py as py


def load_native() -> Any:
    try:
        import omniscrape_core
    except ImportError:
        sys.exit(
            "omniscrape_core is not installed. Build it: cd rust/omniscrape_core && maturin develop --release"
        )
    omniscrape_core.set_fallbacks(py.idna_host, py.decode_attribute)
    return omniscrape_core


def make_urls(rng: random.Random, count: int) -> list[str]:
    urls = []
    for i in range(count):
        url = f"https://www.Example.com/shop/category-{rng.randrange(40)}/item-{i % (count * 3 // 4)}"
        if i % 3 == 0:
            url += f"?page={rng.randrange(9)}&sort=price&utm_source=mail&utm_campaign=c{i % 7}"
        elif i % 7 == 0:
            url += "/../caf\u00e9/%7euser?q=a b#reviews"
        urls.append(url)
    return urls


def make_page(rng: random.Random, links: int) -> str:
    rows = []
    for i in range(links):
        rows.append(
            f'<li class="card card-{i % 5}" data-id="{i}"><a class="title link" href="/item/{i % (links * 4 // 5)}?ref=list&amp;p={i % 9}">'
            f'<img src="/img/{i}.jpg" alt="Item {i}"></a><p class="text">{" ".join(rng.choices(WORDS, k=18))}</p>'
            f'<span class="price">{rng.randrange(999)}.00</span></li>\n'
        )
    head = (
        "<!doctype html><html><head><title>List</title><script>"
        + "var a = '<a href=x>';\n" * 200
        + "</script></head>"
    )
    return f"{head}<body><!-- list --><ul>{''.join(rows)}</ul></body></html>"


WORDS = [
    "the",
    "of",
    "and",
    "data",
    "page",
    "product",
    "review",
    "price",
    "delivery",
    "order",
    "small",
    "large",
    "blue",
    "green",
    "engine",
    "remote",
    "office",
    "team",
]


def best(function: Callable[[], object], rounds: int) -> float:
    """Seconds for one call. Short calls are repeated until a round takes 20 ms."""
    started = time.perf_counter()
    function()
    repeat = max(1, round(0.02 / max(time.perf_counter() - started, 1e-7)))
    results = []
    for _ in range(rounds):
        started = time.perf_counter()
        for _ in range(repeat):
            function()
        results.append((time.perf_counter() - started) / repeat)
    return min(results)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--rounds", type=int, default=7)
    rounds = parser.parse_args().rounds

    native = load_native()
    rng = random.Random(1)
    urls = make_urls(rng, 5000)
    base = "https://www.example.com/shop/"
    page = make_page(rng, 400)
    text = " ".join(rng.choices(WORDS, k=2000))
    blob = page.encode() * 4
    hashes = [rng.getrandbits(64) - 2**63 for _ in range(10_000)]
    hashes += [h ^ (1 << rng.randrange(62)) for h in hashes[:200]]

    cases: list[tuple[str, Callable[[], object], Callable[[], object]]] = [
        (
            f"normalize_url, {len(urls)} single calls",
            lambda: [py.normalize_url(url, base) for url in urls],
            lambda: [native.normalize_url(url, base) for url in urls],
        ),
        (
            f"normalize_many, {len(urls)} URLs (normalize, hash, dedupe)",
            lambda: py.normalize_many(urls, base),
            lambda: native.normalize_many(urls, base),
        ),
        (
            f"extract_links_fast, {len(page) // 1024} KB page",
            lambda: py.extract_links_fast(page, base),
            lambda: native.extract_links_fast(page, base),
        ),
        (
            "simhash64, 2000 words",
            lambda: py.simhash64(text),
            lambda: native.simhash64(text),
        ),
        (
            f"near_duplicates, 1 against {len(hashes)}",
            lambda: py.near_duplicates(hashes[0], hashes, 3),
            lambda: native.near_duplicates(hashes[0], hashes, 3),
        ),
        (
            f"near_duplicate_pairs among {len(hashes)}",
            lambda: py.near_duplicate_pairs(hashes, 3),
            lambda: native.near_duplicate_pairs(hashes, 3),
        ),
        (
            f"url_hash, {len(urls)} single calls",
            lambda: [py.content_hash(url.encode()) for url in urls],
            lambda: [native.content_hash(url.encode()) for url in urls],
        ),
        (
            f"content_hash, {len(blob) // 1024} KB",
            lambda: py.content_hash(blob),
            lambda: native.content_hash(blob),
        ),
        (
            f"hamming, {len(hashes)} single calls *",
            lambda: [py.hamming(h, 12345) for h in hashes],
            lambda: [native.hamming(h, 12345) for h in hashes],
        ),
    ]
    print(f"Python {platform.python_version()}, {platform.machine()}, best of {rounds} rounds\n")
    print(f"{'':58}{'Python':>12}{'Rust':>12}{'speedup':>10}")
    for name, python_version, rust_version in cases:
        if python_version() != rust_version():
            sys.exit(f"{name}: the two versions disagree")
        slow, fast = best(python_version, rounds), best(rust_version, rounds)
        print(f"{name:58}{slow * 1000:>9.3f} ms{fast * 1000:>9.3f} ms{slow / fast:>9.1f}x")
    print(
        "\n* omniscrape.net.urls uses the Python version: it also takes unsigned hashes, and either is quick."
    )


if __name__ == "__main__":
    main()
