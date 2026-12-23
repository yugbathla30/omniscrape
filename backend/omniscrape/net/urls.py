"""URL identity, content fingerprints and fast link extraction.

Everything here exists twice: in Python (`net/_urls_py.py`) and in Rust (`rust/omniscrape_core`), with identical results,
because hashes written by one worker are compared by another that may not have the native module. The Rust version is used
when it is installed and speaks the same `SEMANTICS` version. Set OMNI_DISABLE_NATIVE=1 to force Python.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable, Sequence
from typing import Any

import tldextract

from omniscrape.net import _urls_py as _py

__all__ = [
    "MAX_URL_LENGTH",
    "NATIVE",
    "SEMANTICS",
    "UrlScope",
    "canonical_host",
    "content_hash",
    "extract_links_fast",
    "hamming",
    "host_of",
    "is_public_suffix",
    "is_same_or_subdomain",
    "near_duplicate_pairs",
    "near_duplicates",
    "normalize_many",
    "normalize_url",
    "registrable_domain",
    "resolve_url",
    "simhash64",
    "url_hash",
]

log = logging.getLogger(__name__)

SEMANTICS = _py.SEMANTICS
MAX_URL_LENGTH = _py.MAX_URL_LENGTH

canonical_host = _py.canonical_host
resolve_url = _py.resolve_url
hamming = _py.hamming  # too small to gain from Rust, and this one takes unsigned hashes as well


def _load_native() -> Any:
    if os.environ.get("OMNI_DISABLE_NATIVE", "").lower() in ("1", "true", "yes"):
        return None
    try:
        import omniscrape_core
    except ImportError:
        return None
    if getattr(omniscrape_core, "SEMANTICS", None) != SEMANTICS:
        log.warning("omniscrape_core was built for another version, using Python. Rebuild it with maturin.")
        return None
    omniscrape_core.set_fallbacks(_py.idna_host, _py.decode_attribute)
    return omniscrape_core


_native = _load_native()
NATIVE: bool = _native is not None


def _encodable(text: str) -> str:
    """Lone surrogates can't be encoded or handed to Rust. Replace them the same way on both paths."""
    try:
        text.encode()
    except UnicodeEncodeError:
        return text.encode("utf-8", "replace").decode()
    return text


def normalize_url(url: str, base: str | None = None) -> str | None:
    """Absolute http(s) URL in canonical form, or None when it can't be one.

    Lower-cases scheme and host, applies IDNA, drops default ports, fragments (except `#!` routes), tracking parameters and
    session ids, resolves dot segments, normalizes percent-encoding and sorts query parameters by name. A trailing slash is
    kept as it is. URLs that carry a user name or password are unusable by design.
    """
    if _native is None:
        return _py.normalize_url(url, base)
    try:
        return _native.normalize_url(url, base)
    except UnicodeEncodeError:  # lone surrogates can't be handed to Rust
        return _py.normalize_url(url, base)


def normalize_many(urls: Iterable[str], base: str | None = None) -> list[tuple[str, str]]:
    """(normalized URL, hash) for every usable URL, without duplicates, in input order."""
    if _native is None:
        return _py.normalize_many(urls, base)
    urls = list(urls)
    try:
        return _native.normalize_many(urls, base)
    except UnicodeEncodeError:
        return _py.normalize_many(urls, base)


def url_hash(normalized: str) -> str:
    """32 hex characters (BLAKE2b-128)."""
    return content_hash(normalized.encode("utf-8", "replace"))


def content_hash(data: bytes) -> str:
    """32 hex characters (BLAKE2b-128)."""
    return _py.content_hash(data) if _native is None else _native.content_hash(data)


def simhash64(text: str) -> int:
    """Signed 64-bit SimHash over three-word shingles. Similar texts differ in few bits. 0 means there were no words."""
    text = _encodable(text)
    return _py.simhash64(text) if _native is None else _native.simhash64(text)


def near_duplicates(target: int, hashes: Sequence[int], max_distance: int = 3) -> list[int]:
    """Indices of the hashes within max_distance bits of target, in order."""
    impl = _py if _native is None else _native
    return impl.near_duplicates(target, hashes, max_distance)


def near_duplicate_pairs(hashes: Sequence[int], max_distance: int = 3) -> list[tuple[int, int]]:
    """Every pair (i, j), i < j, of hashes within max_distance bits of each other, sorted.

    The output is quadratic when many hashes are the same, so remove exact duplicates first.
    """
    impl = _py if _native is None else _native
    return impl.near_duplicate_pairs(hashes, max_distance)


def extract_links_fast(html: str, base_url: str) -> list[str]:
    """Normalized, unique links in document order: href of a and area, plus link rel=next. Honours <base href>."""
    html = _encodable(html)
    if _native is None:
        return _py.extract_links_fast(html, base_url)
    try:
        return _native.extract_links_fast(html, base_url)
    except UnicodeEncodeError:  # base_url has lone surrogates
        return _py.extract_links_fast(html, base_url)


# --------------------------------------------------------------------------- hosts and domains

# Offline: the list bundled with tldextract, never a download. Private suffixes count, so alice.github.io and bob.github.io
# are different sites and one can't trigger a cool-down for the other.
_suffixes = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None, include_psl_private_domains=True)


def host_of(url: str) -> str:
    """Host in canonical lower-case ASCII, without port or IPv6 brackets. Empty when there is none."""
    parts = _py.split_url(url)
    if parts is None or parts.authority is None:
        return ""
    host = _py.split_authority(parts.authority.rpartition("@")[2])
    return host[0].strip("[]") if host else ""


def registrable_domain(url_or_host: str) -> str:
    """The site a host belongs to: shop.example.co.uk -> example.co.uk. IPs, localhost and bare suffixes return the host."""
    if "://" in url_or_host:
        host = host_of(url_or_host)
    else:
        host = host_of(f"http://{url_or_host}") or host_of(
            f"http://[{url_or_host}]"
        )  # second try: a bare IPv6
    if not host or ":" in host or host.replace(".", "").isdigit():
        return host
    return _suffixes(host).top_domain_under_public_suffix or host


def is_public_suffix(host: str) -> bool:
    """True for com, co.uk or github.io, where every subdomain belongs to somebody else."""
    return bool(host) and _suffixes(host).suffix == host


def is_same_or_subdomain(host: str, domain: str) -> bool:
    return bool(domain) and (host == domain or host.endswith(f".{domain}"))


# --------------------------------------------------------------------------- crawl scope


class _Pattern:
    """One include or exclude rule.

    `re:<regex>` searches the whole URL. Otherwise `*` matches anything and the pattern has to match from start to end: from
    the path when it starts with "/", else from the scheme. A pattern without `*` matches anywhere in the URL. Not case
    sensitive, except for regular expressions.
    """

    __slots__ = ("_parts", "_path_only", "_regex")

    def __init__(self, pattern: str):
        self._regex = re.compile(pattern[3:]) if pattern.startswith("re:") else None
        pattern = pattern.strip().lower()
        self._parts = pattern.split("*")
        self._path_only = pattern.startswith("/")

    def matches(self, url: str) -> bool:
        if self._regex is not None:
            return self._regex.search(url) is not None
        url = url.lower()
        first, *middle = self._parts
        if not middle:
            return first in url
        if self._path_only:
            url = url[url.index("/", url.index("://") + 3) :]
        # Plain searches instead of a translated regex: many stars would make a regex backtrack for minutes.
        *middle, last = middle
        if not url.startswith(first):
            return False
        position = len(first)
        for part in middle:
            found = url.find(part, position)
            if found < 0:
                return False
            position = found + len(part)
        return len(url) - len(last) >= position and url.endswith(last)


class UrlScope:
    """Which URLs a job may visit. Built once per job."""

    def __init__(
        self,
        start_urls: Iterable[str],
        allowed_domains: Iterable[str] = (),
        include_patterns: Iterable[str] = (),
        exclude_patterns: Iterable[str] = (),
    ):
        self._start = {normalized for url in start_urls if (normalized := normalize_url(url))}
        allowed = {domain for entry in allowed_domains if (domain := self._domain(entry))}
        self.domains = frozenset(allowed or {host_of(url).removeprefix("www.") for url in self._start})
        self._include = [_Pattern(p) for p in include_patterns if p.strip()]
        self._exclude = [_Pattern(p) for p in exclude_patterns if p.strip()]

    @staticmethod
    def _domain(entry: str) -> str:
        """People type example.com, *.example.com, example.com:8080 or a full address."""
        entry = entry.strip().removeprefix("*.")
        return host_of(entry if "://" in entry else f"http://{entry}")

    def in_domain(self, url: str) -> bool:
        host = host_of(url)
        return any(is_same_or_subdomain(host, domain) for domain in self.domains)

    def allows(self, url: str) -> bool:
        normalized = normalize_url(url)
        if normalized is None or not self.in_domain(normalized):
            return False
        if any(pattern.matches(normalized) for pattern in self._exclude):
            return False
        if not self._include or normalized in self._start:
            return True
        return any(pattern.matches(normalized) for pattern in self._include)
