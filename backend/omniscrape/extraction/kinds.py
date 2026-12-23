"""File kinds by extension and media type, without importing the parsers behind them."""

from __future__ import annotations

from typing import Literal
from urllib.parse import unquote, urlsplit

SUPPORTED_DOCUMENTS: dict[str, tuple[str, ...]] = {
    "pdf": (".pdf",),
    "docx": (".docx", ".docm", ".dotx"),
    "xlsx": (".xlsx", ".xlsm", ".xltx"),
    "pptx": (".pptx", ".pptm", ".ppsx"),
    "csv": (".csv",),
    "tsv": (".tsv", ".tab"),
    "txt": (".txt", ".text", ".log"),
    "md": (".md", ".markdown", ".mdown", ".rst"),
}
_KIND_OF = {extension: kind for kind, extensions in SUPPORTED_DOCUMENTS.items() for extension in extensions}
_TYPES = {
    "application/pdf": "pdf",
    "application/x-pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-excel.sheet.macroenabled.12": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "text/csv": "csv",
    "application/csv": "csv",
    "text/tab-separated-values": "tsv",
    "text/markdown": "md",
    "text/x-markdown": "md",
}
_LEGACY = frozenset({".doc", ".xls", ".ppt", ".odt", ".ods", ".odp", ".rtf", ".epub"})
_MEDIA = frozenset(
    [
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".avif",
        ".svg",
        ".bmp",
        ".tif",
        ".tiff",
        ".ico",
        ".heic",
        ".mp4",
        ".m4v",
        ".webm",
        ".mov",
        ".avi",
        ".mkv",
        ".ogv",
        ".m3u8",
        ".mpd",
        ".mp3",
        ".m4a",
        ".aac",
        ".ogg",
        ".oga",
        ".opus",
        ".wav",
        ".flac",
        ".wma",
        ".vtt",
        ".srt",
    ]
)


def extension(url_or_path: str) -> str:
    path = urlsplit(url_or_path).path if "//" in url_or_path[:12] else url_or_path.split("?")[0].split("#")[0]
    name = unquote(path[-300:]).rsplit("/", 1)[-1].lower()
    return f".{name.rsplit('.', 1)[-1]}" if "." in name else ""


def extension_kind(path: str) -> Literal["document", "media"] | None:
    found = extension(path)
    if found in _KIND_OF or found in _LEGACY:
        return "document"
    return "media" if found in _MEDIA else None


def is_document_url(url: str) -> bool:
    """The address ends in a document type this platform can read."""
    return extension(url) in _KIND_OF


def document_kind(url: str, content_type: str = "") -> str | None:
    """The kind of a document by media type first, then by file name. None when it can't be read.

    Servers often send text/plain or application/octet-stream for CSV and Markdown, so the name decides in those cases.
    """
    media_type = content_type.split(";")[0].strip().lower()
    if media_type in _TYPES:
        return _TYPES[media_type]
    by_name = _KIND_OF.get(extension(url))
    if by_name and (
        not media_type
        or media_type
        in (
            "text/plain",
            "application/octet-stream",
            "binary/octet-stream",
            "application/zip",
            "application/x-zip-compressed",
            "application/vnd.ms-excel",
            "application/force-download",
            "application/download",
        )
    ):
        return by_name
    if media_type == "text/plain":
        return "txt"
    return (
        by_name
        if by_name and not media_type.startswith(("text/html", "application/xhtml", "application/json"))
        else None
    )
