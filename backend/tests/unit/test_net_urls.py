"""URL normalization, scope, hashing and link extraction. The parity tests run the same input through Python and Rust."""

from __future__ import annotations

import hashlib
import os
import random
import subprocess
import sys

import httpx
import pytest

from omniscrape.net import _urls_py as py
from omniscrape.net import urls

try:
    import omniscrape_core as native

    native.set_fallbacks(py.idna_host, py.decode_attribute)
except ImportError:
    native = None

IMPLEMENTATIONS = [pytest.param(py, id="python")]
IMPLEMENTATIONS.append(
    pytest.param(
        native, id="rust", marks=pytest.mark.skipif(native is None, reason="native module not built")
    )
)
both = pytest.mark.parametrize("impl", IMPLEMENTATIONS)
needs_native = pytest.mark.skipif(native is None, reason="native module not built")

CANONICAL = [
    ("HTTP://Example.COM", "http://example.com/"),
    ("http://example.com:80/", "http://example.com/"),
    ("https://example.com:0443/", "https://example.com/"),
    ("http://example.com:443/", "http://example.com:443/"),
    ("https://example.com:/x", "https://example.com/x"),
    ("https://example.com.", "https://example.com/"),
    # path
    ("https://example.com/a/./b/../c", "https://example.com/a/c"),
    ("https://example.com/a/%2e%2E/b", "https://example.com/b"),
    ("https://example.com/../../a/..", "https://example.com/"),
    ("https://example.com/a/b/.", "https://example.com/a/b/"),
    ("https://example.com/a//b/", "https://example.com/a//b/"),
    ("https://example.com/a", "https://example.com/a"),
    ("https://example.com/a/", "https://example.com/a/"),
    ("https://example.com/.well-known/x", "https://example.com/.well-known/x"),
    # percent-encoding
    ("https://example.com/%7Ejoe/%41%2f%2F", "https://example.com/~joe/A%2F%2F"),
    ("https://example.com/caf%c3%a9", "https://example.com/caf%C3%A9"),
    ("https://example.com/café a|b", "https://example.com/caf%C3%A9%20a%7Cb"),
    ("https://example.com/100%/%zz", "https://example.com/100%25/%25zz"),
    ("https://example.com/%2541", "https://example.com/%2541"),
    # query
    ("https://example.com/?", "https://example.com/"),
    ("https://example.com?q=1", "https://example.com/?q=1"),
    ("https://example.com/?b=2&a=1&b=1&&", "https://example.com/?a=1&b=2&b=1"),
    ("https://example.com/?a&a=&a=1", "https://example.com/?a&a=&a=1"),
    ("https://example.com/?q=a+b%20c&u=http://x.y/?z", "https://example.com/?q=a+b%20c&u=http://x.y/?z"),
    (
        "https://example.com/?utm_source=a&UTM_Campaign=b&gclid=c&fbclid=d&mc_eid=e&id=7",
        "https://example.com/?id=7",
    ),
    ("https://example.com/?%75tm_source=a", "https://example.com/"),
    ("https://example.com/?PHPSESSID=abc&sid=" + "a1" * 16, "https://example.com/"),
    ("https://example.com/?sid=42&session_id=keynote", "https://example.com/?session_id=keynote&sid=42"),
    ("https://example.com/a;jsessionid=AB12?x=1", "https://example.com/a?x=1"),
    ("https://example.com/a;JSessionID=1/b;v=1", "https://example.com/a/b;v=1"),
    # fragment
    ("https://example.com/#section", "https://example.com/"),
    ("https://example.com/#!/inbox/é", "https://example.com/#!/inbox/%C3%A9"),
    ("https://example.com/#!", "https://example.com/"),
    # what browsers forgive
    ("  https://example.com/a\n\tb \x00", "https://example.com/ab"),
    ("https:\\\\example.com\\a?b=\\", "https://example.com/a?b=%5C"),
    # hosts
    ("https://bücher.example/", "https://xn--bcher-kva.example/"),
    ("https://EXAMPLE。com/", "https://example.com/"),
    ("https://my_shop.example.com/", "https://my_shop.example.com/"),
    ("http://127.1/", "http://127.0.0.1/"),
    ("http://0x7f000001/", "http://127.0.0.1/"),
    ("http://017700000001/", "http://127.0.0.1/"),
    ("http://１２７.0.0.1/", "http://127.0.0.1/"),
    ("http://[::FFFF:127.0.0.1]:8080/", "http://[::ffff:7f00:1]:8080/"),
    ("http://[2001:db8:0:0:1:0:0:1]/", "http://[2001:db8::1:0:0:1]/"),
    ("http://[::]/", "http://[::]/"),
]

UNUSABLE = [
    "",
    "example.com/path",
    "/relative",
    "//example.com/",
    "#top",
    "mailto:joe@example.com",
    "javascript:void(0)",
    "data:text/html,<a>",
    "ftp://example.com/",
    "file:///etc/passwd",
    "localhost:8000",
    "http:",
    "http://",
    "http:///path",
    "http://?q",
    "http:/example.com",
    "http://user@example.com/",
    "http://user:secret@example.com/",
    "http://example.com:0/",
    "http://example.com:65536/",
    "http://example.com:99999999999999999999/",
    "http://example.com:٣/",
    "http://example..com/",
    "http://.example.com/",
    "http://exa mple.com/",
    "http://exam%70le.com/",
    "http://" + "a" * 64 + ".com/",
    "http://" + "a." * 127 + "com/",
    "http://256.0.0.1/",
    "http://1.2.3.4.5/",
    "http://1.2.3.08/",
    "http://a.b.1/",
    "http://4294967296/",
    "http://[::1/",
    "http://[::1]x/",
    "http://[fe80::1%25eth0]/",
    "http://[1.2.3.4]/",
    "https://example.com/" + "a" * 5000,
    "https://example.com/" + "é" * 1000 + "a" * 1000,
    "https://example.com/\ud800",
]


@both
@pytest.mark.parametrize(("url", "expected"), CANONICAL)
def test_canonical_form(impl, url, expected):
    assert impl.normalize_url(url) == expected
    assert impl.normalize_url(expected) == expected, "normalizing twice must change nothing"
    assert str(httpx.URL(expected)) == expected, "httpx must send exactly the URL that was checked"


@pytest.mark.parametrize("url", UNUSABLE)
def test_unusable(url):
    assert urls.normalize_url(url) is None
    assert py.normalize_url(url) is None


@both
@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        ("", "https://example.com/a/b?q=1"),
        ("#frag", "https://example.com/a/b?q=1"),
        ("?p=2", "https://example.com/a/b?p=2"),
        ("c", "https://example.com/a/c"),
        ("./c?x", "https://example.com/a/c?x"),
        ("../c", "https://example.com/c"),
        ("/c", "https://example.com/c"),
        ("//cdn.example.com/c", "https://cdn.example.com/c"),
        ("http://other.example/", "http://other.example/"),
        ("mailto:a@b.c", None),
        ("a:b", None),
        ("./a:b", "https://example.com/a/a:b"),
    ],
)
def test_relative_references(impl, reference, expected):
    assert impl.normalize_url(reference, "https://example.com/a/b?q=1#top") == expected


def test_bases_that_are_not_urls():
    assert urls.normalize_url("a", "example.com") is None
    assert urls.normalize_url("a", "file:///x/") is None
    assert urls.normalize_url("https://example.com/a", "nonsense") == "https://example.com/a"


def test_resolve_url_keeps_the_query():
    url = "https://example.com/?b=1&a=2&utm_source=x&sid=" + "0" * 32
    assert urls.resolve_url("?" + url.partition("?")[2], "https://example.com/") == url


def test_hosts_and_domains():
    assert urls.host_of("https://user@Shop.Example.com:8443/x") == "shop.example.com"
    assert urls.host_of("http://[::1]:80/") == "::1"
    assert urls.host_of("nonsense") == ""
    for value, expected in {
        "shop.example.co.uk": "example.co.uk",
        "https://a.b.example.com:8443/x": "example.com",
        "example.com.": "example.com",
        "alice.github.io": "alice.github.io",
        "localhost": "localhost",
        "http://127.0.0.1:9000/": "127.0.0.1",
        "::1": "::1",
        "http://[2001:db8::1]/": "2001:db8::1",
        "co.uk": "co.uk",
        "": "",
    }.items():
        assert urls.registrable_domain(value) == expected, value


# --------------------------------------------------------------------------- scope


def test_scope_defaults_to_the_start_hosts():
    scope = urls.UrlScope(["https://www.example.com/jobs", "https://docs.example.org/"], [], [], [])
    for url in (
        "https://example.com/",
        "http://www.example.com/x",
        "https://blog.example.com/",
        "https://docs.example.org/a",
    ):
        assert scope.in_domain(url), url
    for url in (
        "https://example.org/",
        "https://notexample.com/",
        "https://example.com.evil.net/",
        "mailto:a@example.com",
    ):
        assert not scope.in_domain(url), url


def test_scope_accepts_domains_as_people_type_them():
    scope = urls.UrlScope(
        ["https://a.example/"],
        ["*.One.example", "https://two.example/path", "three.example:8080", " "],
        [],
        [],
    )
    assert scope.domains == {"one.example", "two.example", "three.example"}
    assert not scope.allows("https://a.example/")


@pytest.mark.parametrize(
    ("pattern", "url", "expected"),
    [
        ("/jobs/*", "https://example.com/jobs/1", True),
        ("/jobs/*", "https://example.com/old/jobs/1", False),
        ("*/jobs/*", "https://example.com/old/jobs/1", True),
        ("/jobs/*/apply", "https://example.com/jobs/1/apply", True),
        ("/jobs/*/apply", "https://example.com/jobs/1/apply/now", False),
        ("/a*a", "https://example.com/a", False),
        ("https://example.com/b*", "https://example.com/blog", True),
        ("LOGIN", "https://example.com/user/login?x", True),
        ("*.pdf", "https://example.com/a.pdf", True),
        ("*", "https://example.com/", True),
        (r"re:/item/\d+$", "https://example.com/item/42", True),
        (r"re:/item/\d+$", "https://example.com/item/x", False),
    ],
)
def test_patterns(pattern, url, expected):
    start = ["https://example.com/start"]
    assert urls.UrlScope(start, [], [pattern], []).allows(url) is expected
    assert urls.UrlScope(start, [], [], [pattern]).allows(url) is not expected


def test_start_urls_pass_include_but_not_exclude_patterns():
    start = ["https://example.com/?utm_source=mail"]
    assert urls.UrlScope(start, [], ["/jobs/*"], []).allows("https://example.com/")
    assert not urls.UrlScope(start, [], ["/jobs/*"], ["re:com/$"]).allows("https://example.com/")


def test_many_stars_stay_fast():
    scope = urls.UrlScope(["https://example.com/"], [], ["*a" * 100 + "*b"], [])
    assert not scope.allows("https://example.com/" + "a" * 3000)


# --------------------------------------------------------------------------- hashes


@both
def test_hashes(impl):
    data = "https://example.com/é".encode()
    expected = hashlib.blake2b(data, digest_size=16).hexdigest()
    assert urls.url_hash(data.decode()) == urls.content_hash(data) == expected
    assert impl.content_hash(data) == expected
    assert impl.content_hash(data * 1000) == hashlib.blake2b(data * 1000, digest_size=16).hexdigest()
    assert impl.normalize_many(
        ["https://b.example", "x:y", "https://a.example/", "https://b.example/#z"]
    ) == [
        ("https://b.example/", urls.url_hash("https://b.example/")),
        ("https://a.example/", urls.url_hash("https://a.example/")),
    ]


@both
def test_simhash(impl):
    words = [f"word{i * i % 1009}" for i in range(600)]
    text = " ".join(words)
    edited = " ".join([*words[:300], "inserted", *words[300:]])
    other = " ".join(f"other{i * i % 997}" for i in range(600))
    assert -(2**63) <= impl.simhash64(text) < 2**63
    assert impl.simhash64(text) == impl.simhash64(text.upper().replace(" ", " \n-- "))
    assert impl.hamming(impl.simhash64(text), impl.simhash64(edited)) <= 4
    assert impl.hamming(impl.simhash64(text), impl.simhash64(other)) > 15
    assert impl.simhash64("") == impl.simhash64("... \n !") == 0
    assert impl.hamming(-1, 0) == 64


@both
def test_near_duplicates(impl):
    hashes = [0, 1, -1, 7, 0, 1 << 62, -(1 << 63)]
    assert impl.near_duplicates(0, hashes, 1) == [0, 1, 4, 5, 6]
    assert impl.near_duplicate_pairs(hashes, 1) == [(0, 1), (0, 4), (0, 5), (0, 6), (1, 4), (4, 5), (4, 6)]
    assert impl.near_duplicate_pairs(hashes, 0) == [(0, 4)]
    assert len(impl.near_duplicate_pairs(hashes, 64)) == 21
    assert impl.near_duplicate_pairs(hashes, -1) == []


# --------------------------------------------------------------------------- links

PAGE = """<!doctype html><html><head><title>A <a href=/title></title>
<link rel=stylesheet href=/s.css><link rel="Next" href="/jobs?page=2&amp;utm_source=x">
<script>document.write("<a href='/script'>x</a>")</script><style>/* <a href=/style> */</style></head>
<body><!-- <a href=/comment> --><a href="/jobs/1">One</a><A class='x' HREF='/jobs/2#apply'>Two</A>
<a href=/jobs/1?gclid=5>One again</a><a name="anchor"><a href="mailto:x@example.com">mail</a>
<map><area shape=rect href="../up"></map><noscript><a href=/noscript>n</a></noscript>
<template><a href=/template></a></template><p title="<a href=/attribute>">text < a href=/text ></p>
<a href="//cdn.example.com/x">cdn</a><textarea><a href=/textarea></textarea><a href="https://other.example">o</a></body>"""

LINKS = [
    "https://example.com/jobs?page=2",
    "https://example.com/jobs/1",
    "https://example.com/jobs/2",
    "https://example.com/up",
    "https://example.com/noscript",
    "https://cdn.example.com/x",
    "https://other.example/",
]


@both
def test_extract_links(impl):
    assert impl.extract_links_fast(PAGE, "https://example.com/a/b") == LINKS


@both
def test_base_and_references(impl):
    page = "<a href=x?a=1&copy=2&amp;b=&#51;&eacute;><base target=t><base href=/root/><base href=/no/>"
    assert impl.extract_links_fast(page, "https://example.com/a/b") == [
        "https://example.com/root/x?a=1&b=3%C3%A9&copy=2"
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("a&amp;b&ampc&amp", "a&b&ampc&"),
        ("&copy=1&copy;=1&copyx&copy", "&copy=1©=1&copyx©"),
        ("&notit;&not/&bogus;&", "&notit;¬/&bogus;&"),
        ("&#x26;&#38&#0;&#xD800;", "&&\ufffd\ufffd"),
    ],
)
def test_character_references(value, expected):
    assert py.decode_attribute(value) == expected


@both
def test_hostile_markup_is_linear(impl):
    for markup in (
        "<a " * 100_000,
        "<a href='" * 50_000,
        "<!--" * 100_000,
        "<script>" * 50_000,
        "<a" + " x=" * 100_000,
        "<title></titl" * 50_000,
        "<!" + "-" * 300_000,
        "&" * 10_000 + "<a href='" + "&#" * 100_000 + "'>",
        "<" * 300_000,
    ):
        assert len(impl.extract_links_fast(markup, "https://example.com/")) <= 1


# --------------------------------------------------------------------------- parity


@needs_native
def test_parity_on_mangled_urls():
    rng = random.Random(20261222)
    pieces = [url for url, _ in CANONICAL] + [u for u in UNUSABLE if u.isprintable()]
    tokens = [
        *"/:@?#[].%&=;!\\ \t\né日¼ⅷ\u00ad\u200d",
        "..",
        "%2e",
        "%2F",
        "0x",
        "::",
        "http://",
        "https:",
        ";jsessionid=",
        "sid=",
    ]
    tokens += ["utm_x=1", "ß", "ﬀ.com", "xn--", "\U0001f600", "１", "。"]
    bases = [None, "https://example.com/a/b?q=1#x", "http://[::1]:81", "nonsense"]
    for _ in range(30_000):
        url = rng.choice(pieces)
        for _ in range(rng.randint(0, 4)):
            at = rng.randint(0, len(url))
            url = url[:at] + rng.choice(tokens) + url[at + rng.randint(0, 3) :]
        base = rng.choice(bases)
        expected = py.normalize_url(url, base)
        assert native.normalize_url(url, base) == expected, (url, base)
        if expected is not None:
            assert py.normalize_url(expected) == expected, (url, base)
            assert str(httpx.URL(expected)) == expected


@needs_native
def test_parity_on_mangled_markup():
    rng = random.Random(7)
    tokens = [
        *"<>/=!-'\"&; \n\x00?",
        "<a ",
        "<a href=",
        " href='",
        'href="/x"',
        "</a>",
        "<!--",
        "-->",
        "--!>",
        "<script>",
        "</script>",
    ]
    tokens += [
        "<title>",
        "</title ",
        "<base href=/b/>",
        "<link rel=next ",
        "rel='x next'",
        "<template>",
        "</template>",
        "&amp;",
    ]
    tokens += [
        "&copy",
        "&#x2f;",
        "&sol;",
        "x",
        "K",
        "é",
        "<plaintext>",
        "<linK href=/k rel=next>",
        "ſcript>",
        "href",
        "a:b",
    ]
    found = 0
    for _ in range(30_000):
        markup = "".join(rng.choices(tokens, k=rng.randint(1, 30)))
        expected = py.extract_links_fast(markup, "https://example.com/d/")
        assert native.extract_links_fast(markup, "https://example.com/d/") == expected, markup
        found += bool(expected)
    assert found > 1000, "the generator must produce links, or this proves nothing"


@needs_native
def test_parity_of_fingerprints():
    rng = random.Random(3)
    alphabet = [
        chr(c)
        for c in (
            *range(0x250),
            0x3B1,
            0xE01,
            0x1000,
            0x1780,
            0x2014,
            0x3042,
            0x4E2D,
            0xAC00,
            0xE001,
            0xFF21,
            0x1F600,
            0x20001,
        )
    ]
    for _ in range(400):
        text = "".join(rng.choices(alphabet, k=rng.randint(0, 200)))
        assert native.simhash64(text) == py.simhash64(text), text
    # Every code point lands in the same class.
    for start in range(0, 0x110000, 0x400):
        text = " ".join(f"a{chr(c)}b" for c in range(start, start + 0x400, 7) if not 0xD800 <= c < 0xE000)
        assert native.simhash64(text) == py.simhash64(text), hex(start)
    hashes = [rng.getrandbits(64) - 2**63 for _ in range(300)]
    hashes += [h ^ (1 << rng.randrange(63)) for h in hashes]
    for distance in (0, 1, 3, 8, 25, 64):
        assert native.near_duplicate_pairs(hashes, distance) == py.near_duplicate_pairs(hashes, distance)
        assert native.near_duplicates(hashes[0], hashes, distance) == py.near_duplicates(
            hashes[0], hashes, distance
        )


def test_unpaired_surrogates_do_not_crash():
    assert urls.simhash64("a \ud800 b") == urls.simhash64("a ? b")
    assert urls.extract_links_fast("<a href=/x>\udfff", "https://example.com/") == ["https://example.com/x"]
    page = "<a href=/x><a href=https://b.example>"
    assert urls.extract_links_fast(page, "https://example.com/\udfff") == ["https://b.example/"]
    assert urls.normalize_url("/x", "https://example.com/\udfff") is None
    assert urls.normalize_many(["https://example.com/\ud800", "https://example.com"]) == [
        ("https://example.com/", urls.url_hash("https://example.com/"))
    ]


def test_python_can_be_forced():
    code = "from omniscrape.net import urls; print(urls.NATIVE, urls.normalize_url('HTTP://A.example'))"
    env = {**os.environ, "OMNI_DISABLE_NATIVE": "1"}
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    assert result.stdout.split() == ["False", "http://a.example/"]
