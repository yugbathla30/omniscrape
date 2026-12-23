"""Content decoding that can't be made to use more memory than allowed, and charset detection.

HTTPX inflates whatever arrives in one go, so 64 KiB from the network can become 64 MB (gzip) or gigabytes (brotli) before
any size check runs. These decoders hand out bounded pieces instead, and the caller stops when it has had enough.
"""

from __future__ import annotations

import codecs
import re
import zlib
from collections.abc import Iterator
from typing import Any, Protocol

from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError

try:
    import brotli

    # Only versions with an output limit are safe to use.
    brotli.Decompressor().process(b"", output_buffer_limit=1)
except (ImportError, TypeError, AttributeError):
    brotli = None

PIECE = 64 * 1024
ACCEPT_ENCODING = "gzip, deflate, br" if brotli else "gzip, deflate"


class Decoder(Protocol):
    def feed(self, data: bytes) -> Iterator[bytes]: ...

    def finish(self) -> None:
        """Raises FetchError when the compressed data ended early."""


class _Identity:
    def feed(self, data: bytes) -> Iterator[bytes]:
        yield data

    def finish(self) -> None:
        pass


class _Zlib:
    """gzip (also several members in a row) and deflate, with or without the zlib header."""

    def __init__(self, wbits: int | None):
        self._wbits = wbits  # None: deflate, decide by the first two bytes
        self._inflate: Any = None
        self._pending = b""
        self._members = 0
        self._done = False

    def feed(self, data: bytes) -> Iterator[bytes]:
        data = self._pending + data
        self._pending = b""
        if self._wbits is None:
            if len(data) < 2:
                self._pending = data
                return
            has_header = data[0] & 0x0F == 8 and int.from_bytes(data[:2]) % 31 == 0
            self._wbits = zlib.MAX_WBITS if has_header else -zlib.MAX_WBITS
        while data and not self._done:
            if self._inflate is None:
                # Servers pad with zeros or junk. Only another gzip header starts a new member.
                if self._members and (self._wbits < 16 or not data.startswith(b"\x1f")):
                    self._done = True
                    return
                self._inflate = zlib.decompressobj(self._wbits)
                self._members += 1
            try:
                piece = self._inflate.decompress(data, PIECE)
            except zlib.error as exc:
                raise _damaged() from exc
            data = self._inflate.unconsumed_tail
            if self._inflate.eof:
                data = self._inflate.unused_data
                self._inflate = None
            if piece:
                yield piece

    def finish(self) -> None:
        if self._pending or self._inflate is not None:
            raise _ended_early()


class _Brotli:
    def __init__(self) -> None:
        self._decompressor = brotli.Decompressor()
        self._started = False

    def feed(self, data: bytes) -> Iterator[bytes]:
        self._started = self._started or bool(data)
        try:
            # Below the limit it may still hold output back, so only an empty piece means it wants more input.
            while (piece := self._decompressor.process(data, output_buffer_limit=PIECE)) or (
                not self._decompressor.can_accept_more_data()
            ):
                data = b""
                yield piece
        except brotli.error as exc:
            raise _damaged() from exc

    def finish(self) -> None:
        if self._started and not self._decompressor.is_finished():
            raise _ended_early()


def decoder_for(content_encoding: str) -> Decoder:
    names = [n for name in content_encoding.lower().split(",") if (n := name.strip()) and n != "identity"]
    if not names:
        return _Identity()
    if len(names) == 1:  # stacked encodings are only seen in attacks
        if names[0] in ("gzip", "x-gzip"):
            return _Zlib(zlib.MAX_WBITS | 16)
        if names[0] == "deflate":
            return _Zlib(None)
        if names[0] == "br" and brotli:
            return _Brotli()
    raise FetchError(f"Unsupported content encoding: {content_encoding[:60]}", ErrorClass.UNSUPPORTED_CONTENT)


def _damaged() -> FetchError:
    return FetchError("The compressed response is damaged", ErrorClass.PARSE_ERROR)


def _ended_early() -> FetchError:
    return FetchError("The compressed response ended early", ErrorClass.CONNECTION)


# --------------------------------------------------------------------------- charset

_BOMS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
_META_CHARSET = re.compile(rb"""<meta\s[^>]*?charset\s*=\s*["']?\s*([A-Za-z0-9_:.\-]+)""", re.IGNORECASE)
_XML_ENCODING = re.compile(rb"""^\s*<\?xml\s[^>]*?encoding\s*=\s*["']([A-Za-z0-9_:.\-]+)""")
_SNIFF_BYTES = 4096

# What browsers support, as Python codec names. Python has codecs that are no charsets for web pages (unicode_escape, idna,
# utf-7), and a server must not be able to choose those.
# fmt: off
_CHARSETS = frozenset({
    "utf-8", "utf-16", "utf-16-le", "utf-16-be", "cp866", "iso8859-2", "iso8859-3", "iso8859-4", "iso8859-5",
    "iso8859-6", "iso8859-7", "iso8859-8", "iso8859-10", "iso8859-13", "iso8859-14", "iso8859-15",
    "iso8859-16", "koi8-r", "koi8-u", "mac-roman", "mac-cyrillic", "cp874", "cp1250", "cp1251", "cp1252",
    "cp1253", "cp1254", "cp1255", "cp1256", "cp1257", "cp1258", "gb18030", "big5hkscs", "euc_jp",
    "iso2022_jp", "cp932", "cp949",
})
# fmt: on
_ALIASES = {
    "windows-874": "cp874",
    "iso-8859-8-i": "iso8859-8",
    "x-mac-cyrillic": "mac-cyrillic",
    "x-sjis": "cp932",
}
# Pages are routinely labelled with the smaller charset while using the larger one.
_SUPERSETS = {
    "ascii": "cp1252",
    "iso8859-1": "cp1252",
    "iso8859-9": "cp1254",
    "iso8859-11": "cp874",
    "tis-620": "cp874",
    "gb2312": "gb18030",
    "gbk": "gb18030",
    "big5": "big5hkscs",
    "shift_jis": "cp932",
    "euc_kr": "cp949",
}


def _codec(label: str) -> str | None:
    label = label.strip("\"' ").lower()
    if not label or len(label) > 40:
        return None
    try:
        name = codecs.lookup(_ALIASES.get(label, label)).name
    except (LookupError, UnicodeError, ValueError):
        return None
    name = _SUPERSETS.get(name, name)
    return name if name in _CHARSETS else None


def detect_charset(content_type: str, body: bytes) -> str | None:
    """Python codec for the body: Content-Type header, then byte order mark, then <meta> or the XML declaration."""
    media_type, _, parameters = content_type.partition(";")
    if media_type.strip().lower().startswith(("image/", "audio/", "video/", "font/")):
        return None
    declared = next(
        (value for p in parameters.split(";") if (value := p.strip()).lower().startswith("charset=")), ""
    )
    bom = next((codec for mark, codec in _BOMS if body.startswith(mark)), None)
    codec = _codec(declared.partition("=")[2])
    if codec == "utf-8" and bom == "utf-8-sig":
        return bom  # same charset, and the mark doesn't end up in the text
    if codec is None:
        codec = bom
    if codec is None:
        head = body[:_SNIFF_BYTES]
        if found := _XML_ENCODING.search(head) or _META_CHARSET.search(head):
            codec = _codec(found[1].decode("ascii"))
            if codec and codec.startswith("utf-16"):
                codec = "utf-8"  # the declaration itself was readable as ASCII, so it is wrong
    if codec == "cp1252":
        try:
            body.decode(codec)
        except UnicodeDecodeError:  # Python leaves five bytes undefined that browsers accept
            return "latin-1"
    return codec
