"""Pure Python half of net/urls.py. `rust/omniscrape_core` mirrors it line by line.

Any change to a result here needs the same change in Rust and a new SEMANTICS number in both, or workers would disagree on
URL hashes. Nothing may depend on Unicode tables that differ between Python and Rust versions: character classes are fixed
ranges, case folding is ASCII only, and Rust calls back into `idna_host` and `decode_attribute` for the rare cases that need
real tables.
"""

from __future__ import annotations

import hashlib
import html
import ipaddress
import re
from collections.abc import Iterable, Sequence
from html.entities import html5
from itertools import pairwise
from typing import NamedTuple

import idna

SEMANTICS = 1
MAX_URL_LENGTH = 4096

# --------------------------------------------------------------------------- splitting

_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*):")
_C0_AND_SPACE = "".join(map(chr, range(0x21)))
_DROP_TAB_NEWLINE = {9: None, 10: None, 13: None}


class UrlParts(NamedTuple):
    scheme: str | None  # lower case
    authority: str | None
    path: str
    query: str | None
    fragment: str


def split_url(url: str) -> UrlParts | None:
    """Split the way browsers do: control characters trimmed, tabs and newlines removed, backslashes read as slashes."""
    if len(url) > 2 * MAX_URL_LENGTH:
        return None
    try:
        url.encode()
    except UnicodeEncodeError:  # lone surrogates
        return None
    url = url.strip(_C0_AND_SPACE).translate(_DROP_TAB_NEWLINE)
    if len(url) > MAX_URL_LENGTH:
        return None
    url, _, fragment = url.partition("#")
    head, has_query, query = url.partition("?")
    head = head.replace("\\", "/")
    scheme = None
    if match := _SCHEME.match(head):
        scheme = match[1].lower()
        head = head[match.end() :]
    authority = None
    if head.startswith("//"):
        slash = head.find("/", 2)
        authority, head = (head[2:], "") if slash < 0 else (head[2:slash], head[slash:])
    return UrlParts(scheme, authority, head, query if has_query else None, fragment)


def split_authority(authority: str) -> tuple[str, int | None] | None:
    """(canonical host, port) without user info. IPv6 hosts keep their brackets. None when either is invalid."""
    if authority.startswith("["):
        host, bracket, rest = authority.partition("]")
        if not bracket or (rest and rest[0] != ":"):
            return None
        host, port = host + bracket, rest[1:]
    else:
        host, _, port = authority.partition(":")
    canonical = canonical_host(host)
    if canonical is None:
        return None
    if not port:
        return canonical, None
    if not (port.isascii() and port.isdigit()):
        return None
    number = int(port)
    return (canonical, number) if 0 < number <= 65535 else None


# --------------------------------------------------------------------------- hosts

_HOST = re.compile(r"[a-z0-9_-]{1,63}(?:\.[a-z0-9_-]{1,63})*")
_HEX_NUMBER = re.compile(r"0x[0-9a-f]*")


def idna_host(host: str) -> str | None:
    """ASCII form of an international host name."""
    try:
        return idna.encode(host, uts46=True).decode("ascii")
    except (UnicodeError, ValueError, IndexError):  # idna.IDNAError is a UnicodeError
        return None


def canonical_host(host: str) -> str | None:
    """Lower-case ASCII host. IPv4 in any spelling the C library accepts (0x7f.1, 2130706433, 0177.0.0.1) becomes dotted
    decimal, so it can't hide from an address check. IPv6 has to be in brackets and comes back compressed."""
    if len(host) > 255:
        return None
    if host.startswith("["):
        return _canonical_ipv6(host[1:-1]) if host.endswith("]") else None
    if not host.isascii():
        host = idna_host(host) or ""
    host = host.lower().removesuffix(".")
    if len(host) > 253 or not _HOST.fullmatch(host):
        return None
    last = host.rpartition(".")[2]
    if last.isdigit() or _HEX_NUMBER.fullmatch(last):
        return _canonical_ipv4(host)
    return host


def _canonical_ipv4(host: str) -> str | None:
    """WHATWG IPv4 parser: one to four decimal, octal or hexadecimal numbers, the last one filling the remaining bytes."""
    numbers = []
    for part in host.split("."):
        if _HEX_NUMBER.fullmatch(part):
            numbers.append(int(part[2:] or "0", 16))
        elif len(part) > 1 and part[0] == "0":
            if part.strip("01234567"):
                return None
            numbers.append(int(part, 8))
        elif part.isdigit():
            numbers.append(int(part))
        else:
            return None
    if len(numbers) > 4 or any(n > 255 for n in numbers[:-1]) or numbers[-1] >= 256 ** (5 - len(numbers)):
        return None
    value = numbers[-1] + sum(n << (24 - 8 * i) for i, n in enumerate(numbers[:-1]))
    return ".".join(str(value >> shift & 255) for shift in (24, 16, 8, 0))


def _canonical_ipv6(text: str) -> str | None:
    if "%" in text:  # zone ids only make sense on the local link
        return None
    try:
        packed = ipaddress.IPv6Address(text).packed
    except ValueError:
        return None
    # Not str(address): Python 3.13 and Rust print IPv4-mapped addresses differently from Python 3.12.
    groups = [f"{int.from_bytes(packed[i : i + 2]):x}" for i in range(0, 16, 2)]
    best_start, best_length, start = 0, 0, None
    for i, group in enumerate([*groups, "end"]):
        if group == "0":
            start = i if start is None else start
        elif start is not None:
            if i - start > best_length:
                best_start, best_length = start, i - start
            start = None
    if best_length < 2:
        return f"[{':'.join(groups)}]"
    return f"[{':'.join(groups[:best_start])}::{':'.join(groups[best_start + best_length :])}]"


# --------------------------------------------------------------------------- paths and queries

_UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_CLEAN = re.compile(r"[A-Za-z0-9\-._~!$&'()*+,;=:@/]*")
_UNSAFE_PATH = re.compile(rb"%([0-9A-Fa-f]{2})|[^A-Za-z0-9\-._~!$&'()*+,;=:@/]")
_UNSAFE_QUERY = re.compile(rb"%([0-9A-Fa-f]{2})|[^A-Za-z0-9\-._~!$&'()*+,;=:@/?]")
_JSESSIONID = re.compile(r";jsessionid=[^;/]*", re.IGNORECASE | re.ASCII)
_HEX_SESSION = re.compile(r"[0-9A-Fa-f]{32,}")

TRACKING_PREFIXES = ("utm_", "hsa_", "aspsessionid")
# fmt: off
TRACKING_PARAMS = frozenset({
    "gclid", "gclsrc", "dclid", "gbraid", "wbraid", "gad_source", "gad_campaignid", "srsltid", "fbclid",
    "msclkid", "yclid", "ysclid", "twclid", "ttclid", "igshid", "igsh", "li_fat_id", "epik", "rb_clickid",
    "irclickid", "mc_cid", "mc_eid", "mkt_tok", "_ga", "_gl", "_hsenc", "_hsmi", "hsctatracking", "vero_id",
    "vero_conv", "oly_anon_id", "oly_enc_id", "wickedid", "_openstat", "_branch_match_id", "jsessionid",
    "phpsessid", "cftoken", "zenid", "oscsid",
})
# fmt: on
# Also used for real content (a conference session, a story id), so they only go when the value looks like a session token.
SESSION_PARAMS = frozenset({"sid", "sessionid", "session_id"})


def _escape(text: str, unsafe: re.Pattern[bytes]) -> str:
    """Decode what never needed encoding, upper-case the other escapes, encode everything a URL can't hold."""
    if _CLEAN.fullmatch(text):
        return text

    def fix(match: re.Match[bytes]) -> bytes:
        if match[1] is None:
            return b"%%%02X" % match[0][0]
        byte = int(match[1], 16)
        return bytes((byte,)) if byte in _UNRESERVED else b"%" + match[1].upper()

    return unsafe.sub(fix, text.encode()).decode("ascii")


def _remove_dot_segments(path: str) -> str:
    if "/." not in path:
        return path
    segments: list[str] = []
    parts = path.split("/")[1:]
    for i, part in enumerate(parts):
        if part == "..":
            if segments:
                segments.pop()
        elif part != ".":
            segments.append(part)
            continue
        if i == len(parts) - 1:
            segments.append("")
    return "/" + "/".join(segments)


def _is_tracking(pair: str) -> bool:
    name, _, value = pair.partition("=")
    name = name.lower()
    if name in TRACKING_PARAMS or name.startswith(TRACKING_PREFIXES):
        return True
    return name in SESSION_PARAMS and _HEX_SESSION.fullmatch(value) is not None


def _clean_query(query: str) -> str:
    pairs = [pair for pair in query.split("&") if pair and not _is_tracking(pair)]
    pairs.sort(key=lambda pair: pair.partition("=")[0])  # stable, so repeated names keep their order
    return "&".join(pairs)


# --------------------------------------------------------------------------- normalizing


def _join(parts: UrlParts, base: str | None) -> UrlParts | None:
    """RFC 3986 reference resolution. None when the result isn't an absolute http(s) URL."""
    if parts.scheme is None:
        origin = split_url(base) if base is not None else None
        if origin is None or origin.scheme is None or origin.authority is None:
            return None
        if parts.authority is not None:
            parts = parts._replace(scheme=origin.scheme)
        else:
            path, query = parts.path, parts.query
            if not path:
                path = origin.path
                query = origin.query if query is None else query
            elif not path.startswith("/"):
                path = origin.path[: origin.path.rfind("/") + 1] + path
            parts = UrlParts(origin.scheme, origin.authority, path, query, parts.fragment)
    if parts.scheme not in ("http", "https") or not parts.authority:
        return None
    return parts


def _canonicalize(url: str, base: str | None, *, clean: bool) -> str | None:
    parts = split_url(url)
    parts = _join(parts, base) if parts else None
    if parts is None or parts.authority is None or "@" in parts.authority:
        return None
    host_port = split_authority(parts.authority)
    if host_port is None:
        return None
    host, port = host_port
    path = _escape(parts.path, _UNSAFE_PATH)
    query = _escape(parts.query or "", _UNSAFE_QUERY)
    fragment = _escape(parts.fragment, _UNSAFE_QUERY) if parts.fragment.startswith("!") else ""
    if not path.startswith("/"):
        path = "/" + path
    if clean:
        if ";" in path:
            path = _JSESSIONID.sub("", path)
        query = _clean_query(query)
    default_port = 443 if parts.scheme == "https" else 80
    result = f"{parts.scheme}://{host}"
    if port is not None and port != default_port:
        result += f":{port}"
    result += _remove_dot_segments(path)
    if query:
        result += f"?{query}"
    if len(fragment) > 1:
        result += f"#{fragment}"
    return result if len(result) <= MAX_URL_LENGTH else None


def normalize_url(url: str, base: str | None = None) -> str | None:
    return _canonicalize(url, base, clean=True)


def resolve_url(url: str, base: str | None = None) -> str | None:
    """Like normalize_url, but keeps every query parameter in its place. For redirects, which have to be followed exactly."""
    return _canonicalize(url, base, clean=False)


def normalize_many(urls: Iterable[str], base: str | None = None) -> list[tuple[str, str]]:
    unique = dict.fromkeys(normalized for url in urls if (normalized := normalize_url(url, base)))
    return [(url, content_hash(url.encode())) for url in unique]


def content_hash(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=16).hexdigest()


# --------------------------------------------------------------------------- near-duplicate text

# Scripts written without spaces: every character counts as a word.
_UNSPACED = (
    "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3100-\u312f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    "\U00020000-\U0003ffff"
)
# Punctuation, symbols, private use (icon fonts) and emoji.
_SEPARATORS = (
    "\x00-/:-@\\[-`{-\xbf\u1680\u2000-\u2bff\u3000-\u303f\ue000-\uf8ff\ufe00-\ufe6f\ufeff-\uff0f\uff1a-\uff20"
    "\uff3b-\uff40\uff5b-\uff65\ufff0-\uffff\U0001f000-\U0001faff"
)
_WORD = re.compile(f"[^{_SEPARATORS}{_UNSPACED}]+|[{_UNSPACED}]")
_BIT_TABLES = [bytes(value >> bit & 1 for value in range(256)) for bit in range(8)]
_MASK = (1 << 64) - 1


def simhash64(text: str) -> int:
    words = _WORD.findall(text.encode().lower().decode())  # bytes.lower() is ASCII only
    if not words:
        return 0
    shingles = [" ".join(words[i : i + 3]) for i in range(max(1, len(words) - 2))]
    digests = b"".join([hashlib.blake2b(s.encode(), digest_size=8).digest() for s in shingles])
    result = 0
    for byte in range(8):
        column = digests[byte::8]
        for bit, table in enumerate(_BIT_TABLES):
            if 2 * column.translate(table).count(1) > len(shingles):
                result |= 1 << (8 * byte + bit)
    return result - (1 << 64) if result >> 63 else result


def hamming(a: int, b: int) -> int:
    return ((a ^ b) & _MASK).bit_count()


def near_duplicates(target: int, hashes: Sequence[int], max_distance: int = 3) -> list[int]:
    return [i for i, other in enumerate(hashes) if ((target ^ other) & _MASK).bit_count() <= max_distance]


def near_duplicate_pairs(hashes: Sequence[int], max_distance: int = 3) -> list[tuple[int, int]]:
    """Hashes within d bits share at least one of d + 1 bands, so only those that share a band are compared."""
    if max_distance < 0:
        return []
    bands = min(max_distance + 1, 64)
    edges = [band * 64 // bands for band in range(bands + 1)]
    masks = [(1 << high) - (1 << low) for low, high in pairwise(edges)]
    if max_distance >= 64:
        masks = [0]
    pairs = []
    for band, mask in enumerate(masks):
        buckets: dict[int, list[int]] = {}
        for i, value in enumerate(hashes):
            buckets.setdefault(value & mask, []).append(i)
        for bucket in buckets.values():
            for position, i in enumerate(bucket):
                for j in bucket[position + 1 :]:
                    difference = (hashes[i] ^ hashes[j]) & _MASK
                    # A pair that shares an earlier band was found there already.
                    if difference.bit_count() <= max_distance and all(difference & m for m in masks[:band]):
                        pairs.append((i, j))
    pairs.sort()
    return pairs


# --------------------------------------------------------------------------- links

_WS = r"\t\n\f\r "
# Possessive quantifiers keep every pattern linear on hostile markup. An "=" without a readable value (an unclosed quote)
# makes the tag unmatchable, and as in the HTML standard everything after it is lost.
_VALUE = rf"[{_WS}]*+=[{_WS}]*+(?:\"([^\"]*+)\"|'([^']*+)'|(?![\"'])([^{_WS}>]*+))"
_ATTRIBUTE = re.compile(rf"[{_WS}/]*+([^{_WS}/>][^{_WS}/>=]*+)(?:{_VALUE}|(?![{_WS}]*+=))")
_ATTRIBUTES = re.compile(
    rf"(?:[{_WS}/]*+[^{_WS}/>][^{_WS}/>=]*+"
    rf"(?:[{_WS}]*+=[{_WS}]*+(?:\"[^\"]*+\"|'[^']*+'|(?![\"'])[^{_WS}>]*+)|(?![{_WS}]*+=)))*+[{_WS}/]*+>"
)
_MARKUP = re.compile(rf"<(?:(/?)([A-Za-z][^{_WS}/>]*+)|(!--)|[!?/])")
_COMMENT_END = re.compile(r"--!?>")
_RAW_TEXT = {
    name: re.compile(rf"</{name}(?=[{_WS}/>])", re.IGNORECASE | re.ASCII)
    for name in ("script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes")
}
_LINK_TAGS = frozenset({"a", "area", "link", "base"})
_SPECIAL_TAGS = _LINK_TAGS | _RAW_TEXT.keys() | {"template", "plaintext"}

_REFERENCE = re.compile(r"&(?:#(?:[xX][0-9A-Fa-f]+|[0-9]+);?|[A-Za-z0-9]+;?)")
_LEGACY_ENTITIES = frozenset(name for name in html5 if not name.endswith(";"))
_LONGEST_LEGACY = max(map(len, _LEGACY_ENTITIES))


def decode_attribute(value: str) -> str:
    """Character references as the HTML standard reads them in attributes, where `?a=1&copy=2` has none."""

    def decode(match: re.Match[str]) -> str:
        reference = match[0]
        if reference[1] == "#":
            return html.unescape(reference)
        name = reference[1:]
        if name in html5 and name.endswith(";"):
            return html5[name]
        for length in range(min(len(name), _LONGEST_LEGACY), 1, -1):
            if name[:length] in _LEGACY_ENTITIES:
                following = value[match.start() + 1 + length : match.start() + 2 + length]
                if following == "=" or (following.isascii() and following.isalnum()):
                    return reference
                return html5[name[:length]] + name[length:]
        return reference

    return _REFERENCE.sub(decode, value) if "&" in value else value


def _link_targets(markup: str) -> tuple[str | None, list[str]]:
    """(href of the first <base>, link targets) by the tokenizer rules of the HTML standard, without building a tree."""
    base: str | None = None
    targets: list[str] = []
    position = templates = 0
    while match := _MARKUP.search(markup, position):
        closing, name, comment = match.groups()
        if name is None:
            position = _skip_comment(markup, match.end(), is_comment=comment is not None)
            if position < 0:
                break
            continue
        name = name.lower() if name.isascii() else ""
        end = _ATTRIBUTES.match(markup, match.end())
        if end is None:
            break
        position = end.end()
        if name not in _SPECIAL_TAGS:
            continue
        if closing:
            if name == "template" and templates:
                templates -= 1
        elif name == "template":
            templates += 1
        elif name == "plaintext":
            break
        elif name in _LINK_TAGS:
            if templates:
                continue
            attributes = _attributes(markup, match.end(), position)
            href = attributes.get("href")
            if href is None:
                continue
            if name == "base":
                base = decode_attribute(href) if base is None else base
            elif name != "link" or "next" in _tokens(decode_attribute(attributes.get("rel", ""))):
                targets.append(decode_attribute(href))
        else:
            close = _RAW_TEXT[name].search(markup, position)
            if close is None:
                break
            position = close.start()
    return base, targets


def _skip_comment(markup: str, position: int, *, is_comment: bool) -> int:
    if (
        not is_comment
    ):  # <!doctype>, <?xml?>, </> and other bogus comments. The ">" may be the very next character.
        return markup.find(">", position) + 1 or -1
    for abrupt in (">", "->"):
        if markup.startswith(abrupt, position):
            return position + len(abrupt)
    end = _COMMENT_END.search(markup, position)
    return end.end() if end else -1


def _attributes(markup: str, start: int, end: int) -> dict[str, str]:
    attributes: dict[str, str] = {}
    while match := _ATTRIBUTE.match(markup, start, end):
        name, double, single, bare = match.groups()
        attributes.setdefault(name.lower() if name.isascii() else name, double or single or bare or "")
        start = match.end()
    return attributes


def _tokens(value: str) -> list[str]:
    return re.split(rf"[{_WS}]+", value.lower()) if value.isascii() else []


def extract_links_fast(markup: str, base_url: str) -> list[str]:
    base, targets = _link_targets(markup)
    if base is not None:
        base_url = resolve_url(base, base_url) or base_url
    return list(dict.fromkeys(url for target in targets if (url := normalize_url(target, base_url))))
