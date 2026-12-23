"""Text, tables and metadata from PDF, DOCX, XLSX, PPTX, CSV, TSV, TXT and Markdown files.

Every file gives one `document` record with title, author, dates, counts and text (cut at 200,000 characters, then
`truncated` is true). Its tables become records of the schema's entity when their headers match the fields, otherwise
`table_row` records. A file made of "Label: value" lines, such as a job description, can also become one schema record.

Files are hostile input: compressed size, page and row counts and reading time are limited. Problems raise
ExtractionError: AUTH_REQUIRED for password protection, TOO_LARGE for zip bombs, PARSE_ERROR for damaged files,
UNSUPPORTED_CONTENT for other formats.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import time
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from datetime import time as clock
from typing import Any
from urllib.parse import unquote, urlsplit

from omniscrape.contracts import RecordDraft, SchemaSpec
from omniscrape.enums import ErrorClass
from omniscrape.errors import ExtractionError
from omniscrape.extraction import values
from omniscrape.extraction.detail import find_salary
from omniscrape.extraction.kinds import SUPPORTED_DOCUMENTS, document_kind, is_document_url
from omniscrape.extraction.schema_match import (
    Found,
    SchemaProfile,
    compile_schema,
    judge,
    map_object,
    split_label,
    tidy,
)
from omniscrape.extraction.tables import (
    MAX_COLUMNS,
    MAX_ROWS,
    Grid,
    grid_from_rows,
    read_table,
    row_drafts,
    schema_drafts,
)
from omniscrape.extraction.text import MAX_TEXT, clean, clean_block

MAX_PDF_PAGES = 1000
MAX_TABLE_PAGES = 200
MAX_SECONDS = 60.0
MAX_ZIP_ENTRIES = 20_000
MAX_UNPACKED = 400 * 1024 * 1024
MAX_ENTRY_RATIO = 250  # normal office files compress 5 to 30 times
MAX_SHEETS = 200
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_LEGACY = {
    ".doc": "DOCX or PDF",
    ".xls": "XLSX or CSV",
    ".ppt": "PPTX or PDF",
    ".rtf": "DOCX or PDF",
    ".odt": "DOCX or PDF",
    ".ods": "XLSX or CSV",
    ".odp": "PPTX or PDF",
    ".epub": "PDF or HTML",
}

logging.getLogger("pdfminer").setLevel(logging.ERROR)


@dataclass
class Content:
    """What one reader found in a file."""

    text: str = ""
    grids: list[Grid] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    truncated: bool = False


def extract_document(
    url: str, content_type: str, body: bytes, schema: SchemaSpec | None
) -> list[RecordDraft]:
    """One `document` record, then the records from its tables."""
    kind = _sniff(url, content_type, body)
    try:
        content = _READERS[kind](body)
    except ExtractionError as exc:
        exc.url = exc.url or url
        raise
    except MemoryError as exc:
        raise ExtractionError(
            "The file needs too much memory to read", ErrorClass.TOO_LARGE, url=url
        ) from exc
    except Exception as exc:  # the parsers raise dozens of unrelated types on damaged files
        raise ExtractionError(
            f"The {kind.upper()} file is damaged: {clean(str(exc) or type(exc).__name__, 200)}",
            ErrorClass.PARSE_ERROR,
            url=url,
        ) from exc
    profile = compile_schema(schema) if schema else None
    name = clean(unquote(urlsplit(url).path.rsplit("/", 1)[-1]), 200)
    records: list[RecordDraft] = []
    tables = 0
    for number, grid in enumerate(content.grids, 1):
        table = read_table(grid, profile)
        if not table:
            continue
        tables += 1
        found = schema_drafts(table, profile, url, kind) if profile else []
        records += found or row_drafts(table, number, kind)
        if len(records) >= MAX_ROWS:
            content.truncated = True
            break
    text = content.text[:MAX_TEXT]
    title = (
        clean(content.meta.pop("title", None), 500)
        or (_first_line(text) if kind not in ("csv", "tsv", "xlsx") else "")
        or name
    )
    data = {
        "title": title,
        "kind": kind,
        "filename": name or None,
        **content.meta,
        "tables": tables,
        "word_count": len(text.split()) if text else None,
        "size_bytes": len(body),
        "text": text or None,
        "truncated": True if content.truncated or len(content.text) > MAX_TEXT else None,
        "url": url,
    }
    document = RecordDraft(
        "document",
        {key: value for key, value in data.items() if value not in (None, "")},
        kind,
        0.95 if text or tables else 0.6,
        url,
        True,
    )
    if profile and not any(record.record_type == profile.spec.entity for record in records):
        single = _record_from_text(text, title, profile, url)
        if single:
            records.insert(0, single)
    for record in records:
        record.source_url = url
    return [document, *records]


def _sniff(url: str, content_type: str, body: bytes) -> str:
    """Trust the bytes first: servers often mislabel files."""
    head = body[:1024].lstrip()
    if not head:
        raise ExtractionError("The file is empty", ErrorClass.PARSE_ERROR, url=url)
    if b"%PDF-" in body[:1024]:
        return "pdf"
    kind = document_kind(url, content_type)
    if body[:4] == b"PK\x03\x04":
        return _office_kind(body, url)
    if body[:8] == _OLE:
        if kind in ("docx", "xlsx", "pptx"):
            raise ExtractionError("The file is protected with a password", ErrorClass.AUTH_REQUIRED, url=url)
        raise ExtractionError(
            "This is an old Office format. Look for a DOCX, XLSX, PPTX or PDF version.",
            ErrorClass.UNSUPPORTED_CONTENT,
            url=url,
        )
    ending = "." + urlsplit(url).path.lower().rsplit(".", 1)[-1]
    if ending in _LEGACY and kind is None:
        raise ExtractionError(
            f"{ending[1:].upper()} files can't be read. Look for a {_LEGACY[ending]} version.",
            ErrorClass.UNSUPPORTED_CONTENT,
            url=url,
        )
    if kind in ("pdf", "docx", "xlsx", "pptx"):
        what = "an HTML page" if re.match(rb"(?i)<!doctype html|<html", head) else "something else"
        raise ExtractionError(
            f"The address promises a {kind.upper()} file but returned {what}", ErrorClass.PARSE_ERROR, url=url
        )
    if kind is None:
        raise ExtractionError(
            f"No reader for {content_type or 'this file type'}", ErrorClass.UNSUPPORTED_CONTENT, url=url
        )
    if b"\x00" in body[:4096] and body[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise ExtractionError("The file is binary, not text", ErrorClass.PARSE_ERROR, url=url)
    return kind


# --------------------------------------------------------------------------- office files


def _office_kind(body: bytes, url: str) -> str:
    with _open_zip(body) as archive:
        names = set(archive.namelist())
    if "word/document.xml" in names or any(name.startswith("word/document") for name in names):
        return "docx"
    if any(name.startswith("xl/") for name in names):
        return "xlsx"
    if any(name.startswith("ppt/") for name in names):
        return "pptx"
    raise ExtractionError(
        "ZIP archives are not opened. Link to the files inside it instead.",
        ErrorClass.UNSUPPORTED_CONTENT,
        url=url,
    )


def _open_zip(body: bytes) -> zipfile.ZipFile:
    """Check what a ZIP container claims to unpack to before anything is unpacked."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(body))
    except (zipfile.BadZipFile, ValueError, OSError) as exc:
        raise ExtractionError(
            "The file is damaged: its ZIP container can't be read", ErrorClass.PARSE_ERROR
        ) from exc
    entries = archive.infolist()
    total = sum(entry.file_size for entry in entries)
    worst = max(
        (entry.file_size / max(entry.compress_size, 1) for entry in entries if entry.file_size > 5_000_000),
        default=0,
    )
    if len(entries) > MAX_ZIP_ENTRIES or total > MAX_UNPACKED or worst > MAX_ENTRY_RATIO:
        archive.close()
        raise ExtractionError(
            f"The file would unpack to {total // 1_000_000} MB, over the safety limit", ErrorClass.TOO_LARGE
        )
    if any(entry.flag_bits & 0x1 for entry in entries):
        archive.close()
        raise ExtractionError("The file is protected with a password", ErrorClass.AUTH_REQUIRED)
    return archive


def _core_meta(properties: Any) -> dict[str, Any]:
    return {
        "title": clean(getattr(properties, "title", None), 500),
        "author": clean(getattr(properties, "author", None) or getattr(properties, "creator", None), 300),
        "created": _iso(getattr(properties, "created", None)),
        "modified": _iso(getattr(properties, "modified", None)),
        "subject": clean(getattr(properties, "subject", None), 500),
        "keywords": clean(getattr(properties, "keywords", None), 500),
    }


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return (
            value.replace(microsecond=0).isoformat()
            if value.hour or value.minute or value.second
            else value.date().isoformat()
        )
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, clock):
        return value.isoformat()
    return None


def _pages_of(body: bytes) -> int | None:
    """Page count that the word processor stored when the file was saved."""
    with _open_zip(body) as archive:
        if "docProps/app.xml" not in archive.namelist():
            return None
        match = re.search(rb"<Pages>(\d{1,6})</Pages>", archive.read("docProps/app.xml")[:200_000])
    return int(match[1]) if match else None


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _read_docx(body: bytes) -> Content:
    import docx

    _open_zip(body).close()
    document = docx.Document(io.BytesIO(body))
    content = Content(meta={**_core_meta(document.core_properties), "pages": _pages_of(body)})
    lines: list[str] = []
    size = 0
    heading = ""
    for block in document.element.body.iterchildren():
        if block.tag == f"{_W}p":
            line = _word_text(block)
            style = block.find(f"{_W}pPr/{_W}pStyle")
            if (
                line
                and style is not None
                and re.match(r"(?:heading|title|berschrift|überschrift)", style.get(f"{_W}val", ""), re.I)
            ):
                heading = line
                if not content.meta["title"]:
                    content.meta["title"] = line
        elif block.tag == f"{_W}tbl":
            rows = _word_rows(block)
            if len(rows) >= 1 and rows and max(map(len, rows)) >= 2:
                content.grids.append(grid_from_rows(rows, heading))
            line = "\n".join("\t".join(cell for cell in row) for row in rows)
        elif block.tag == f"{_W}sdt":
            line = "\n".join(text for paragraph in block.iter(f"{_W}p") if (text := _word_text(paragraph)))
        else:
            continue
        if line:
            lines.append(line)
            size += len(line)
        if size > MAX_TEXT:
            content.truncated = True
            break
    content.text = clean_block("\n".join(lines))
    return content


def _word_text(element: Any) -> str:
    out = []
    for node in element.iter(f"{_W}t", f"{_W}tab", f"{_W}br"):
        out.append(node.text or "" if node.tag == f"{_W}t" else " ")
    return clean("".join(out), 100_000)


def _word_rows(table: Any) -> list[list[str]]:
    rows: list[list[str]] = []
    for tr in table.iterchildren(f"{_W}tr"):
        row: list[str] = []
        for tc in tr.iterchildren(f"{_W}tc"):
            text = clean(" ".join(t for p in tc.iterchildren(f"{_W}p") if (t := _word_text(p))), 5000)
            properties = tc.find(f"{_W}tcPr")
            span = properties.find(f"{_W}gridSpan") if properties is not None else None
            merged = properties.find(f"{_W}vMerge") if properties is not None else None
            if (
                merged is not None
                and merged.get(f"{_W}val") != "restart"
                and rows
                and len(rows[-1]) > len(row)
            ):
                text = rows[-1][len(row)]
            wide = (
                int(span.get(f"{_W}val", "1"))
                if span is not None and span.get(f"{_W}val", "1").isdigit()
                else 1
            )
            row += [text] * min(wide, MAX_COLUMNS - len(row))
        rows.append(row)
        if len(rows) >= MAX_ROWS:
            break
    return rows


def _read_xlsx(body: bytes) -> Content:
    import openpyxl

    _open_zip(body).close()
    book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True, keep_links=False)
    content = Content(meta={**_core_meta(book.properties), "sheets": len(book.sheetnames)})
    lines: list[str] = []
    size = rows_read = 0
    deadline = time.monotonic() + MAX_SECONDS
    try:
        for sheet in book.worksheets[:MAX_SHEETS]:
            sheet.reset_dimensions()  # files may claim a million empty rows
            rows: list[list[Any]] = []
            blank = 0
            for row in sheet.iter_rows(values_only=True):
                cells = [_sheet_value(value) for value in row[:MAX_COLUMNS]]
                while cells and cells[-1] in (None, ""):
                    cells.pop()
                blank = 0 if cells else blank + 1
                if blank > 200 or rows_read >= MAX_ROWS or time.monotonic() > deadline:
                    content.truncated = (
                        content.truncated or rows_read >= MAX_ROWS or time.monotonic() > deadline
                    )
                    break
                rows.append(cells)
                rows_read += 1
                if cells and size < MAX_TEXT:
                    line = "\t".join("" if value is None else str(value) for value in cells)
                    lines.append(line)
                    size += len(line)
            content.grids += _split_sheet(rows, sheet.title)
            if len(book.sheetnames) > 1:
                lines.append("")
    finally:
        book.close()
    content.text = clean_block("\n".join(lines))
    if size >= MAX_TEXT:
        content.truncated = True
    return content


def _sheet_value(value: Any) -> Any:
    return _iso(value) if isinstance(value, (datetime, date, clock)) else value


def _split_sheet(rows: list[list[Any]], name: str) -> list[Grid]:
    """Blank rows separate tables, unless the next block simply goes on with the same columns."""
    blocks: list[list[list[Any]]] = [[]]
    for row in rows:
        if row:
            blocks[-1].append(row)
        elif blocks[-1]:
            blocks.append([])
    blocks = [block for block in blocks if block]
    joined: list[list[list[Any]]] = []
    for block in blocks:
        width = max(map(len, block))
        texts = all(isinstance(value, str) for value in block[0] if value is not None)
        if joined and (
            len(joined[-1]) == 1
            or (
                width == max(map(len, joined[-1]))
                and not (
                    texts
                    and len(block) > 1
                    and any(not isinstance(v, str) for v in block[1] if v is not None)
                )
            )
        ):
            joined[-1] += block  # a title above the table, or more rows of the same table
        else:
            joined.append(block)
    grids = [grid_from_rows(block, name) for block in joined if max(map(len, block)) >= 2]
    for number, grid in enumerate(grids[1:], 2):
        grid.name = f"{name} ({number})"
    return grids


def _read_pptx(body: bytes) -> Content:
    import pptx

    _open_zip(body).close()
    deck = pptx.Presentation(io.BytesIO(body))
    content = Content(meta={**_core_meta(deck.core_properties), "slides": len(deck.slides)})
    parts: list[str] = []
    notes = 0
    for number, slide in enumerate(deck.slides, 1):
        heading = (
            clean(slide.shapes.title.text_frame.text, 300)
            if slide.shapes.title is not None and slide.shapes.title.has_text_frame
            else ""
        )
        if number == 1 and heading and not content.meta["title"]:
            content.meta["title"] = heading
        lines = [heading] if heading else []
        for shape in _shapes(slide.shapes):
            if getattr(shape, "has_table", False) and shape.has_table:
                rows = [
                    [clean(cell.text, 5000) for cell in row.cells] for row in list(shape.table.rows)[:2000]
                ]
                content.grids.append(grid_from_rows(rows, heading or f"Slide {number}"))
                lines += ["\t".join(row) for row in rows]
            elif getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                text = clean_block(shape.text_frame.text, 20_000)
                if text and text != heading:
                    lines.append(text)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            note = clean_block(slide.notes_slide.notes_text_frame.text, 10_000)
            if note:
                notes += 1
                lines.append(f"Notes: {note}")
        parts.append("\n".join(lines))
        if sum(map(len, parts)) > MAX_TEXT:
            content.truncated = True
            break
    content.meta["slides_with_notes"] = notes or None
    content.text = clean_block("\n\n".join(part for part in parts if part))
    return content


def _shapes(shapes: Iterable[Any], depth: int = 0) -> Iterator[Any]:
    for shape in shapes:
        if hasattr(shape, "shapes") and depth < 6:
            yield from _shapes(shape.shapes, depth + 1)
        else:
            yield shape


# --------------------------------------------------------------------------- PDF


def _read_pdf(body: bytes) -> Content:
    import pdfplumber
    from pdfminer.pdfdocument import PDFEncryptionError, PDFPasswordIncorrect, PDFTextExtractionNotAllowed

    try:
        pdf = pdfplumber.open(io.BytesIO(body), unicode_norm="NFC")
    except Exception as exc:
        cause = exc.args[0] if exc.args and isinstance(exc.args[0], Exception) else exc
        if isinstance(cause, (PDFPasswordIncorrect, PDFEncryptionError, PDFTextExtractionNotAllowed)):
            raise ExtractionError("The PDF is protected with a password", ErrorClass.AUTH_REQUIRED) from exc
        raise
    with pdf:
        info = {str(key): value for key, value in (pdf.metadata or {}).items()}
        count = len(pdf.pages)
        if not count:
            raise ExtractionError("The PDF is damaged: it has no pages", ErrorClass.PARSE_ERROR)
        content = Content(
            meta={
                "title": clean(info.get("Title"), 500), "author": clean(info.get("Author"), 300), "created": _pdf_date(info.get("CreationDate")), "modified": _pdf_date(info.get("ModDate")),
                "subject": clean(info.get("Subject"), 500), "keywords": clean(info.get("Keywords"), 500), "pages": count,
            }
        )  # fmt: skip
        texts: list[str] = []
        size = broken = 0
        deadline = time.monotonic() + MAX_SECONDS
        for number, page in enumerate(pdf.pages[:MAX_PDF_PAGES], 1):
            if size > MAX_TEXT or time.monotonic() > deadline:
                content.truncated = True
                break
            try:
                text = page.extract_text() or ""
                tables = page.extract_tables() if number <= MAX_TABLE_PAGES else []
            except Exception:  # one broken page should not lose the others
                broken += 1
                continue
            finally:
                page.close()
            texts.append(text)
            size += len(text)
            for rows in tables:
                _add_pdf_table(
                    content.grids, [[clean(cell, 5000) for cell in row] for row in rows if row], number
                )
        else:
            content.truncated = content.truncated or count > MAX_PDF_PAGES
        if broken and broken == min(count, MAX_PDF_PAGES):
            raise ExtractionError(
                "The PDF is damaged: none of its pages could be read", ErrorClass.PARSE_ERROR
            )
        content.text = clean_block("\n".join(texts))
        if not content.text:
            content.meta["note"] = "No text layer. The pages are probably scanned images."
        elif broken:
            content.meta["note"] = f"{broken} of {count} pages could not be read"
    return content


def _add_pdf_table(grids: list[Grid], rows: list[list[str]], page: int) -> None:
    """A table that runs over several pages is one table; its repeated header row is dropped."""
    rows = [row for row in rows if any(row)]
    if not rows or max(map(len, rows)) < 2:
        return
    grid = grid_from_rows(rows, f"Page {page}")
    if grids and len(grids[-1].rows[0]) == len(grid.rows[0]) and grids[-1].name:
        first = [cell.text for cell in grids[-1].rows[0]]
        opening = [cell.text for cell in grid.rows[0]]
        last_page = getattr(grids[-1], "footer_from", None)
        if first == opening or (
            last_page is None
            and any(re.fullmatch(r"[\d.,%€$£\s-]+", text) for text in opening if text)
            and page == _page_of(grids[-1]) + 1
        ):
            grids[-1].rows += grid.rows[1:] if first == opening else grid.rows
            return
    grids.append(grid)


def _page_of(grid: Grid) -> int:
    match = re.search(r"\d+", grid.name)
    return int(match.group()) if match else 0


def _pdf_date(value: Any) -> str | None:
    match = re.match(
        r"(?:D:)?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?(?:(Z)|([+-])(\d{2})'?(\d{2})?)?",
        clean(value, 40),
    )
    if not match:
        return None
    year, month, day, hour, minute, second = (int(part) if part else None for part in match.groups()[:6])
    try:
        found = datetime(year or 1, month or 1, day or 1, hour or 0, minute or 0, second or 0)
    except ValueError:
        return None
    if hour is None:
        return found.date().isoformat()
    zone = "+00:00" if match[7] else f"{match[8]}{match[9]}:{match[10] or '00'}" if match[8] else ""
    return found.isoformat() + zone


# --------------------------------------------------------------------------- text files


def decode(body: bytes) -> tuple[str, str]:
    """(text, encoding). Byte order marks first, then UTF-8, then a statistical guess."""
    for mark, encoding in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if body.startswith(mark):
            return body.decode(encoding, "replace"), encoding.removesuffix("-sig")
    try:
        return body.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(body[:200_000]).best()
        if best and best.encoding:
            return body.decode(best.encoding, "replace"), best.encoding.replace("_", "-")
    except (ImportError, LookupError):
        pass
    return body.decode("cp1252", "replace"), "cp1252"


def _read_csv(body: bytes, delimiter: str | None = None) -> Content:
    text, encoding = decode(body)
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    if match := re.match(r"sep=(.)\n", text, re.I):  # Excel's own hint
        delimiter, text = match[1], text[match.end() :]
    delimiter = delimiter or guess_delimiter(text)
    rows: list[list[str]] = []
    truncated = False
    for row in _csv_rows(text, delimiter):
        if any(cell.strip() for cell in row):
            rows.append(row)
        if len(rows) >= MAX_ROWS:
            truncated = True
            break
    if not rows:
        raise ExtractionError("The file has no rows", ErrorClass.PARSE_ERROR)
    width = max(map(len, rows))
    if width >= 3 and len(rows) > 2 and sum(1 for cell in rows[-1] if cell.strip()) == 1:
        rows.pop()  # a closing note such as "File Creation Time: ..."
    grid = grid_from_rows(rows, "")
    first = [cell.strip() for cell in rows[0]]
    if (
        len(rows) > 1
        and all(first)
        and len(set(first)) == len(first)
        and not any(re.search(r"\d{2}|^[\d.,%$-]+$", c) for c in first)
    ):
        grid.head_rows = 1  # delimited files start with their column names, even when every column is text
    return Content(
        clean_block(text[: MAX_TEXT * 2]),
        [grid] if width >= 2 or len(rows) > 1 else [],
        {
            "rows": len(rows),
            "columns": width,
            "encoding": encoding,
            "delimiter": {"\t": "tab"}.get(delimiter, delimiter),
        },
        truncated or len(text) > MAX_TEXT,
    )


def _csv_rows(text: str, delimiter: str) -> Iterator[list[str]]:
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, skipinitialspace=True)
    while True:
        try:
            yield next(reader)
        except StopIteration:
            return
        except csv.Error:  # one oversized or malformed row
            continue


def guess_delimiter(text: str) -> str:
    """The separator that gives most lines the same number of columns."""
    sample = "\n".join(text[:100_000].split("\n")[:60])
    best = (0.0, ",")
    for candidate in (",", ";", "\t", "|"):
        widths = [len(row) for row in _csv_rows(sample, candidate) if row]
        if not widths:
            continue
        typical = max(set(widths), key=widths.count)
        if typical > 1:
            score = widths.count(typical) / len(widths) * min(typical, 12) ** 0.5
            best = max(best, (score, candidate), key=lambda item: item[0])
    return best[1]


def _is_delimited(text: str) -> bool:
    """A table in a .txt file, such as an exchange's symbol directory. Commas don't count: ordinary sentences have them."""
    lines = [line for line in text[:50_000].split("\n")[:40] if line.strip()]
    if len(lines) < 3:
        return False
    for delimiter in "|\t":
        widths = [line.count(delimiter) for line in lines]
        typical = max(set(widths), key=widths.count)
        if typical >= 2 and widths.count(typical) >= len(lines) * 0.8:
            return True
    return False


def _read_txt(body: bytes) -> Content:
    text, encoding = decode(body)
    if _is_delimited(text):
        return _read_csv(body)
    return Content(
        clean_block(text),
        meta={"encoding": encoding, "lines": text.count("\n") + 1},
        truncated=len(text) > MAX_TEXT,
    )


_PIPE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*){0,100}\|?\s*$")


def _read_md(body: bytes) -> Content:
    raw, encoding = decode(body)
    raw = raw.replace("\r\n", "\n")[: MAX_TEXT * 4]
    content = Content(meta={"encoding": encoding}, truncated=len(raw) > MAX_TEXT)
    if front := re.match(r"---\n(.{0,20000}?)\n---\n", raw, re.S):
        for line in front[1].split("\n"):
            name, colon, value = line.partition(":")
            if colon and name.strip().lower() in ("title", "author", "date") and value.strip():
                key = {"date": "created"}.get(name.strip().lower(), name.strip().lower())
                found = values.parse_date(value) if key == "created" else None
                content.meta[key] = (
                    (found.iso if found else None) if key == "created" else value.strip().strip("\"'")
                )
        raw = raw[front.end() :]
    lines = raw.split("\n")
    heading = ""
    headings = 0
    fenced = False
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced and (match := re.match(r"(#{1,6})\s+(.{1,300}?)\s*#*$", line)):
            heading = clean(match[2])
            headings += 1
            if not content.meta.get("title"):
                content.meta["title"] = heading
        elif (
            not fenced
            and "|" in line
            and index + 1 < len(lines)
            and _PIPE_RULE.match(lines[index + 1][:2000])
            and "|" in lines[index + 1]
        ):
            rows = [_pipe_cells(line)]
            index += 2
            while index < len(lines) and "|" in lines[index]:
                rows.append(_pipe_cells(lines[index]))
                index += 1
            grid = grid_from_rows(rows, heading)
            grid.head_rows = 1
            content.grids.append(grid)
            continue
        index += 1
    content.meta["headings"] = headings
    content.text = clean_block(raw)
    return content


def _pipe_cells(line: str) -> list[str]:
    cells = [
        cell.strip().replace("\\|", "|")
        for cell in re.split(r"(?<!\\)\|", line.strip().removeprefix("|").removesuffix("|"))
    ]
    return [
        re.sub(r"\[([^\]]{0,300})\]\([^)]{0,1000}\)", r"\1", cell)
        .replace("`", "")
        .replace("**", "")
        .strip("*_")
        for cell in cells
    ]


_READERS: dict[str, Callable[[bytes], Content]] = {
    "pdf": _read_pdf,
    "docx": _read_docx,
    "xlsx": _read_xlsx,
    "pptx": _read_pptx,
    "csv": _read_csv,
    "tsv": lambda body: _read_csv(body, "\t"),
    "txt": _read_txt,
    "md": _read_md,
}


# --------------------------------------------------------------------------- helpers


def _first_line(text: str) -> str:
    line = next((line for line in text.split("\n", 20)[:20] if len(line.strip()) >= 3), "")
    return clean(line) if len(line) <= 150 and "\t" not in line and line.count(",") < 3 else ""


def _record_from_text(text: str, title: str, profile: SchemaProfile, url: str) -> RecordDraft | None:
    """A document that is one record in prose: "Location: Berlin", "Salary: ..." lines under a title."""
    pairs: dict[str, str] = {}
    for line in text.split("\n")[:2000]:
        if len(line) <= 400 and (pair := split_label(line)):
            pairs.setdefault(pair[0], pair[1])
    if len(pairs) < 2:
        return None
    found = map_object(pairs, profile, url)
    labelled = sum(1 for fp in profile.specific if fp.name in found)
    if labelled < 2:
        return None
    name = profile.by_concept.get("title")
    if name and name.name not in found and title:
        found[name.name] = Found(title, 0.7)
    salary, experience, link = (
        profile.by_concept.get("salary"),
        profile.by_concept.get("experience"),
        profile.by_concept.get("url"),
    )
    if salary and salary.name not in found and (value := find_salary(text)):
        found[salary.name] = Found(value, 0.6)
    if experience and experience.name not in found and (value := values.find_experience(text)):
        found[experience.name] = Found(value, 0.6)
    if link and link.name not in found:
        found[link.name] = Found(url, 0.8)
    confidence = judge(profile, {key: value.score for key, value in found.items()}, strict=True)
    if not confidence:
        return None
    return RecordDraft(
        profile.spec.entity,
        {fp.name: tidy(found[fp.name].value) for fp in profile.fields if fp.name in found},
        "document_text",
        round(confidence * 0.95, 3),
        url,
        True,
    )


__all__ = ["SUPPORTED_DOCUMENTS", "document_kind", "extract_document", "is_document_url"]
