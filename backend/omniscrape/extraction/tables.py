"""Tables from HTML and documents: a clean grid, its headers, and records.

HTML tables with merged cells, nested tables or broken markup go through BeautifulSoup, plain ones through the page's lxml
tree. PDF, DOCX, XLSX, CSV and PPTX tables share the grid functions below.

A `table_row` record maps header to cell and adds `_table` (caption, nearest heading, sheet name or "Table 1"), `_row` (1 for the
first data row) and, where the table is divided by rows that only hold a title, `_section`. `_sign_unknown` lists percentages that stood
beside an icon whose meaning the page doesn't say. Two-column tables with labels on the left become one record.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from bs4 import BeautifulSoup, Tag
from lxml import html as lxml_html

from omniscrape.contracts import PageDocument, RecordDraft, SchemaSpec
from omniscrape.enums import FieldType
from omniscrape.extraction import values
from omniscrape.extraction.dom import CHROME, HEADINGS, HIDDEN_STYLE, Dom, Node, dom_of
from omniscrape.extraction.schema_match import (
    SchemaProfile,
    compile_schema,
    fit,
    is_known_label,
    judge,
    map_headers,
    tidy,
)
from omniscrape.extraction.text import absolute_url, clean

MAX_ROWS = 20_000
MAX_COLUMNS = 200
MAX_SPAN = 200
MAX_TABLES = 100
_CELL_LIMIT = 5000
_BS_LIMIT = 400_000  # characters of markup; larger irregular tables use the lxml path
# "Mkt Cap (₹ Cr)", "Volume (in lakhs)", "Assets, $M": the unit is in the header, and the cells only have the number.
_HEADER_UNIT = re.compile(
    r"(?:\(|\[|,|\bin\b)\s*(?:in\s+)?(?:[$€£¥₹]|Rs\.?|USD|INR|EUR|GBP)?\s*"
    r"(?P<unit>k|thousands?|mn|m|millions?|b|bn|billions?|t|tn|trillions?|cr\.?|crores?|lakhs?|lacs?|lakh crores?)\s*(?:\)|\]|$)",
    re.I,
)
# What screen readers hear after a sortable header: "Yield, not sorted", "Volume: activate to sort column ascending".
_SORT_HINT = re.compile(
    r"\s*[,;:]?\s*\(?(?:not sorted|unsorted|sortable(?: column)?|sort(?:ed)?(?: by [\w ]{1,30})?(?: in)? (?:ascending|descending)(?: order)?|"
    r"(?:click|activate|press|select|tap)\b.{0,40}\bto sort\b.{0,40})\)?\s*$",
    re.I,
)
_ICON_NAME = re.compile(r"\s*\bChevron (?:Right|Left|Up|Down)\b", re.I)
_ICON_THEN_PERCENT = re.compile(r"[\ue000-\uf8ff\U000f0000-\U0010fffd]\s*(?P<number>\d[\d.,]*)\s?%")
# "-5.80 (0.47%)": the change has its sign, and the percentage beside it means the same fall.
_FALL_AND_PERCENT = re.compile(r"(?<![\w.])([-−–])([$€£₹¥]?\d[\d,.]*\s*\()(\d[\d.,]*\s?%\))")
_FOOTNOTE = re.compile(r"[\d*†‡§a-z,\s]{1,6}")
_UNREAD = ("script", "style", "template", "noscript", "svg")
_TOTAL = re.compile(r"^(?:grand |sub)?-?total\b|^(?:summe|gesamt|sum)\b", re.I)


@dataclass(slots=True)
class Cell:
    text: str = ""
    header: bool = False
    link: str = ""
    spanned: bool = False  # filled in from a merged cell
    value: Any = None  # typed value from a spreadsheet
    unsigned: bool = False  # an icon beside the number may mean a fall, but nothing says so


@dataclass(slots=True)
class Grid:
    rows: list[list[Cell]]
    name: str = ""
    head_rows: int = 0  # rows known to be headers, e.g. from <thead>
    footer_from: int | None = None
    context: Node | None = None


@dataclass(slots=True)
class Table:
    name: str
    headers: list[str]
    rows: list[list[Cell]]
    vertical: bool = False  # labels run down the first column; one record
    links: list[dict[str, str]] = field(default_factory=list)
    sections: list[str] = field(default_factory=list)  # the title row above each row


# --------------------------------------------------------------------------- HTML to grids


def read_grids(doc: PageDocument, *, layout: bool = False) -> list[Grid]:
    """Data tables of the page. Layout tables, navigation and single cells are left out."""
    dom = dom_of(doc)
    grids: list[Grid] = []
    seen: dict[str, int] = {}
    heading = ""
    for node in dom.root.walk():
        if node.tag in HEADINGS and node.region != CHROME and node.size:
            heading = node.text(120)
        if node.tag != "table" or node.region == CHROME or len(grids) >= MAX_TABLES:
            continue
        if not layout and _is_layout(node):
            continue
        grid = _grid_of(node)
        if grid and len(grid.rows) >= 1 and max(map(len, grid.rows)) >= 2:
            grid.name = grid.name or heading
            if grid.name:
                seen[grid.name] = seen.get(grid.name, 0) + 1
                if seen[grid.name] > 1:
                    grid.name = f"{grid.name} ({seen[grid.name]})"
            grid.context = node
            grids.append(grid)
    return grids


def _is_layout(node: Node) -> bool:
    if node.get("role") in ("presentation", "none"):
        return True
    rows = headers = cells = nested = big = 0
    for inner in node.walk():
        if inner is node:
            continue
        if inner.tag == "table":
            nested += 1
        elif inner.tag == "tr":
            rows += 1
        elif inner.tag == "th":
            headers += 1
        elif inner.tag == "td":
            cells += 1
            big += inner.size > 1500
        if rows > 60:
            break
    if headers or node.el.find("thead") is not None:
        return False
    return rows <= 1 or cells <= rows or nested > 0 or big * 4 >= max(cells, 1)


def _grid_of(node: Node) -> Grid | None:
    el = node.el
    irregular = el.find(".//table") is not None or el.xpath(
        "boolean(.//@rowspan[. != '1'] or .//@colspan[. != '1'] or .//td//tr)"
    )
    if irregular:
        source = lxml_html.tostring(el, encoding="unicode", with_tail=False)
        if len(source) <= _BS_LIMIT:
            table = BeautifulSoup(source, "lxml").find("table")
            if isinstance(table, Tag):
                return _soup_grid(table)
    return _plain_grid(el)


def _plain_grid(el: Any) -> Grid:
    rows: list[list[Cell]] = []
    head = 0
    footer = None
    for tr in el.iter("tr"):
        section = tr.getparent().tag if tr.getparent() is not None else ""
        cells = []
        for td in tr:
            if td.tag not in ("td", "th") or len(cells) >= MAX_COLUMNS:
                continue
            link = td.find(".//a[@href]")
            raw = " ".join(_read(td)) if len(td) else td.text or ""
            text = _cell_text(raw, td.tag == "th" or section == "thead")
            cells.append(
                Cell(
                    text or _picture_text(td),
                    td.tag == "th",
                    link.get("href") if link is not None else "",
                    unsigned=_unsigned(raw),
                )
            )
        if not cells:
            continue
        if section == "thead" and head == len(rows):
            head += 1
        if section == "tfoot" and footer is None:
            footer = len(rows)
        rows.append(cells)
        if len(rows) >= MAX_ROWS:
            break
    caption = el.find("caption")
    return Grid(rows, clean(caption.text_content(), 200) if caption is not None else "", head, footer)


def _read(el: Any) -> Iterator[str]:
    """The text runs of a cell, without scripts, drawings and hidden parts."""
    if el.text:
        yield el.text
    for child in el:
        if (
            isinstance(child.tag, str)
            and child.tag not in _UNREAD
            and not Dom.hidden(child, child.tag)
            and not _is_footnote(child)
        ):
            yield from _read(child)
        if child.tail:
            yield child.tail


def _is_footnote(el: Any) -> bool:
    """A small link to a note on the same page. "M2" with note 1 is not "M2 1"."""
    if el.tag != "a" or not str(el.get("href", "")).startswith("#"):
        return False
    note = el.find(".//sup") is not None or (el.getparent() is not None and el.getparent().tag == "sup")
    return note and _FOOTNOTE.fullmatch(clean(el.text_content())) is not None


def _cell_text(raw: str, header: bool) -> str:
    text = clean(raw, _CELL_LIMIT)
    if "hevron" in text:
        text = _ICON_NAME.sub("", text).strip()
    if "%)" in text:
        text = _FALL_AND_PERCENT.sub(r"\1\2\1\3", text)
    return (_SORT_HINT.sub("", text) or text) if header else text


def _unsigned(raw: str) -> bool:
    return any(match["number"].strip("0.,") for match in _ICON_THEN_PERCENT.finditer(raw))


def _picture_text(td: Any) -> str:
    image = td.find(".//img[@alt]")
    return clean(image.get("alt"), 200) if image is not None else ""


def _soup_grid(table: Tag) -> Grid:
    """Expand merged cells: each covered position repeats the value."""
    placed: dict[tuple[int, int], Cell] = {}
    head = 0
    footer = None
    row_index = 0
    for tr in table.find_all("tr", limit=MAX_ROWS):
        if tr.find_parent("table") is not table:
            continue
        section = tr.parent.name if tr.parent else ""
        if section == "thead" and head == row_index:
            head += 1
        if section == "tfoot" and footer is None:
            footer = row_index
        column = 0
        for td in tr.find_all(["td", "th"], recursive=False):
            while (row_index, column) in placed:
                column += 1
            if column >= MAX_COLUMNS:
                break
            for hidden in td.find_all(_hidden_tag):
                hidden.extract()
            image = td.find("img", alt=True)
            link = td.find("a", href=True)
            raw = td.get_text(" ")
            text = _cell_text(raw, td.name == "th" or section == "thead") or (
                clean(image.get("alt"), 200) if image else ""
            )
            wide, tall = _span(td.get("colspan")), _span(td.get("rowspan"))
            for down in range(min(tall, MAX_ROWS - row_index)):
                for across in range(min(wide, MAX_COLUMNS - column)):
                    placed.setdefault(
                        (row_index + down, column + across),
                        Cell(
                            text,
                            td.name == "th",
                            str(link["href"]) if link else "",
                            bool(down or across),
                            unsigned=_unsigned(raw),
                        ),
                    )
            column += wide
            if len(placed) > 200_000:
                break
        row_index += 1
    width = max((column for _, column in placed), default=-1) + 1
    rows = [[placed.get((row, column), Cell()) for column in range(width)] for row in range(row_index)]
    rows = [row for row in rows if any(cell.text for cell in row)]
    caption = table.find("caption")
    return Grid(rows, clean(caption.get_text(" "), 200) if caption else "", min(head, len(rows)), footer)


def _hidden_tag(tag: Tag) -> bool:
    style = tag.get("style")
    return (
        tag.name in (*_UNREAD, "table")
        or (
            tag.name == "a"
            and str(tag.get("href", "")).startswith("#")
            and (tag.find("sup") is not None or (tag.parent is not None and tag.parent.name == "sup"))
            and _FOOTNOTE.fullmatch(clean(tag.get_text())) is not None
        )
        or tag.has_attr("hidden")
        or bool(isinstance(style, str) and HIDDEN_STYLE.search(style))
    )


def _span(value: Any) -> int:
    try:
        return max(1, min(MAX_SPAN, int(str(value))))
    except ValueError:
        return 1


# --------------------------------------------------------------------------- grids to tables


def grid_from_rows(rows: Sequence[Sequence[Any]], name: str = "") -> Grid:
    """Grid from plain values, for documents."""
    return Grid([[_cell(value) for value in row[:MAX_COLUMNS]] for row in rows[:MAX_ROWS]], name)


def _cell(value: Any) -> Cell:
    """Numbers and booleans of a spreadsheet keep their type, everything else becomes text."""
    if isinstance(value, bool):
        return Cell("yes" if value else "no", value=value)
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        value = int(value)
    return Cell(clean(value, _CELL_LIMIT), value=value if isinstance(value, (int, float)) else None)


def read_table(grid: Grid, profile: SchemaProfile | None = None) -> Table | None:
    """Work out the headers. None when the grid holds no data."""
    rows = [row for row in grid.rows[: grid.footer_from] if any(cell.text for cell in row)]
    if not rows:
        return None
    width = max(map(len, rows))
    rows = [row + [Cell()] * (width - len(row)) for row in rows]
    if _is_vertical(rows, grid.head_rows, profile):
        headers = unique_headers([row[0].text.rstrip(":： ") for row in rows])
        joined = [
            Cell(
                clean(" ".join(c.text for c in row[1:] if not c.spanned), _CELL_LIMIT),
                link=next((c.link for c in row[1:] if c.link), ""),
            )
            for row in rows
        ]
        return Table(grid.name, headers, [joined], vertical=True)
    # A title row above the headers: one filled cell, or one cell stretched over the whole width.
    lead = 0
    while (
        lead < min(4, len(rows) - 1)
        and width > 1
        and len({c.text for c in rows[lead] if c.text}) == 1
        and (rows[lead][-1].spanned or sum(1 for c in rows[lead] if c.text) == 1)
        and sum(1 for c in rows[lead + 1] if c.text) > 1
    ):
        lead += 1
    name = grid.name or (rows[0][0].text if lead else "")
    rows = rows[lead:]
    count = _header_rows(rows, max(0, grid.head_rows - lead), profile)
    if count:
        headers = _join_headers(rows[:count])
        body = rows[count:]
    else:
        headers, body = [""] * width, rows
    headers = unique_headers(headers)
    labels = [cell.text for cell in rows[0]] if count else []
    body = [row for row in body if not (labels and [cell.text for cell in row] == labels)]
    titles = _title_rows(body, width)
    kept, sections = [], []
    above: list[str] = []
    for index, row in enumerate(body):
        if index in titles:
            # Titles right under each other are a heading and its subheading.
            above = [*above, row[0].text] if index - 1 in titles else [row[0].text]
        else:
            kept.append(row)
            sections.append(" / ".join(above))
    return Table(clean(name, 200), headers, kept, sections=sections) if kept else None


def _title_rows(rows: list[list[Cell]], width: int) -> frozenset[int]:
    """Rows that divide a table instead of holding data: one text over the whole width, or a first cell with nothing beside it."""
    if width < 3:
        return frozenset()
    spanned, bare = set(), set()
    for index, row in enumerate(rows):
        if not row[0].text:
            continue
        if len({cell.text for cell in row if cell.text}) == 1 and all(cell.spanned for cell in row[1:]):
            spanned.add(index)
        elif not any(cell.text or cell.link for cell in row[1:]):
            bare.add(index)
    # A single row without values can be missing data. Several of them, with filled rows in between, are titles.
    if not (2 <= len(bare) <= len(rows) * 0.4 and len(rows) - 1 not in bare):
        bare = set()
    return frozenset(spanned | bare)


def _is_vertical(rows: list[list[Cell]], head_rows: int, profile: SchemaProfile | None) -> bool:
    if sum(1 for row in rows if _DATED.fullmatch(row[0].text)) >= len(rows) * 0.7:
        return False  # a series over time, one row for each date
    if head_rows or len(rows[0]) < 2:
        return False
    width = len(rows[0])
    if all(row[0].header and not any(c.header for c in row[1:]) for row in rows):
        return width == 2 or len(rows) == 1
    if width != 2 or any(cell.header for row in rows for cell in row):
        return False
    labels = [row[0].text for row in rows]
    if sum(1 for label in labels if label.endswith((":", "："))) >= len(rows) * 0.7:
        return True
    return (
        bool(profile)
        and 2 <= len(rows) <= 40
        and len(set(labels)) == len(labels)
        and sum(1 for label in labels if is_known_label(profile, label)) >= max(2, len(rows) * 0.6)
    )


def _header_rows(rows: list[list[Cell]], known: int, profile: SchemaProfile | None) -> int:
    if known:
        return min(known, len(rows) - 1) or (1 if len(rows) == 1 else 0)
    count = 0
    while count < min(4, len(rows) - 1) and all(cell.header or not cell.text for cell in rows[count]):
        count += 1
    if count or len(rows) < 2:
        return count
    first = [cell.text for cell in rows[0]]
    filled = [text for text in first if text]
    if (
        len(filled) < len(first) * 0.6
        or len(set(filled)) < len(filled)
        or any(_is_value(text) for text in filled)
        or max(map(len, filled)) > 60
    ):
        return 0
    if profile and sum(1 for text in filled if is_known_label(profile, text)) >= max(1, len(filled) * 0.5):
        return 1
    below = rows[1 : min(len(rows), 21)]
    for column in range(len(first)):  # a text above a column of numbers or dates is a header
        texts = [row[column].text for row in below if row[column].text]
        if first[column] and texts and sum(1 for text in texts if _is_value(text)) >= len(texts) * 0.6:
            return 1
    repeated = [
        column
        for column in range(len(first))
        if len({row[column].text for row in below}) < len(below) * 0.5
        and first[column] not in {row[column].text for row in below}
    ]
    average = sum(len(cell.text) for row in below for cell in row) / max(
        1, sum(1 for row in below for cell in row if cell.text)
    )
    return 1 if len(below) >= 3 and (repeated or average > 2 * sum(map(len, filled)) / len(filled)) else 0


def _is_value(text: str) -> bool:
    return (
        bool(re.fullmatch(r"[-+(]?[\d.,\s%$€£]+\)?", text))
        or values.is_money(text)
        or (any(c.isdigit() for c in text) and values.is_date(text))
        or "@" in text
        or text.startswith(("http:", "https:"))
    )


def _join_headers(rows: list[list[Cell]]) -> list[str]:
    """Stacked headers read top to bottom: "Revenue" over "2024" becomes "Revenue 2024"."""
    headers = []
    for column in range(len(rows[0])):
        parts = [row[column].text for row in rows if row[column].text]
        headers.append(" ".join(dict.fromkeys(parts)))
    return headers


def unique_headers(headers: Sequence[str]) -> list[str]:
    out: list[str] = []
    for index, header in enumerate(headers, 1):
        name = clean(header, 120) or f"column_{index}"
        candidate, number = name, 2
        while candidate in out:
            candidate, number = f"{name} ({number})", number + 1
        out.append(candidate)
    return out


# --------------------------------------------------------------------------- tables to records


def row_drafts(table: Table, number: int, method: str = "table") -> list[RecordDraft]:
    """One table_row record per data row."""
    named = sum(1 for header in table.headers if not re.fullmatch(r"column_\d+", header)) / max(
        1, len(table.headers)
    )
    confidence = round(0.6 + 0.35 * named, 3)
    drafts = []
    _name_dated_columns(table)
    empty = _empty_columns(table)
    for index, row in enumerate(table.rows, 1):
        data: dict[str, Any] = {}
        for column, (header, cell) in enumerate(zip(table.headers, row, strict=False)):
            if column in empty:
                continue
            value: Any = cell.value if cell.value is not None else cell.text or cell.link
            data[header if not header.startswith("_") else f"column {header}"] = (
                None if value == "" else value
            )
        if any(value is not None for value in data.values()):
            notes: dict[str, Any] = {"_table": table.name or f"Table {number}", "_row": index}
            if table.sections and table.sections[index - 1]:
                notes["_section"] = table.sections[index - 1]
            if unclear := [h for h, cell in zip(table.headers, row, strict=False) if cell.unsigned]:
                notes["_sign_unknown"] = unclear
            drafts.append(
                RecordDraft(
                    "table_row",
                    {**data, **notes},
                    method,
                    confidence,
                )
            )
    return drafts


_DATED = re.compile(
    r"(?:(?:\d{1,2}\s)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s(?:\d{1,2},?\s)?\d{4}|\d{4}-\d{2}(?:-\d{2})?|\d{4}\sQ[1-4]|Q[1-4]\s\d{4}|\d{1,2}[/.]\d{1,2}[/.]\d{2,4}):?",
    re.I,
)


def _name_dated_columns(table: Table) -> None:
    """A list of dates and figures needs no header to be understood. It gets one here, so that the columns have names in an export."""
    unnamed = [i for i, header in enumerate(table.headers) if re.fullmatch(r"column_\d+", header)]
    if len(table.rows) < 3 or 0 not in unnamed or "Date" in table.headers:
        return
    dated = [row for row in table.rows if _DATED.fullmatch(row[0].text)]
    if len(dated) < len(table.rows) * 0.7:
        return
    table.headers[0] = "Date"
    for row in dated:
        row[0].text = row[0].text.rstrip(":")
    others = [i for i in unnamed[1:] if any(row[i].text for row in dated if i < len(row))]
    if len(others) == 1 and sum(_is_value(row[others[0]].text) for row in dated) >= len(dated) * 0.7:
        table.headers[others[0]] = "Value"


def _empty_columns(table: Table) -> frozenset[int]:
    """Columns that say nothing: always empty, or without a header and holding the same button, or only a link, in every row."""
    if len(table.rows) < 3:
        return frozenset()
    out = set()
    for column, header in enumerate(table.headers):
        cells = [row[column] for row in table.rows if column < len(row)]
        texts = {cell.text for cell in cells}
        unnamed = re.fullmatch(r"column_\d+", header) is not None
        if (texts == {""} and (unnamed or not any(cell.link for cell in cells))) or (
            unnamed
            and len(texts - {""}) == 1
            and max(map(len, texts)) <= 20
            and not any(map(str.isdigit, "".join(texts)))
        ):
            out.add(column)
    return frozenset(out) if len(out) < len(table.headers) else frozenset()


def schema_drafts(
    table: Table, profile: SchemaProfile, base: str = "", method: str = "table"
) -> list[RecordDraft]:
    """Records whose fields were matched by the column headers. Empty when the table is about something else."""
    chosen = map_headers(table.headers, profile)
    if not chosen or not judge(profile, {name: score for name, (_, score) in chosen.items()}):
        return []
    if len(profile.fields) >= 3 and len(chosen) < 2:
        return []
    url = profile.by_concept.get("url") or profile.by_concept.get("application_url")
    title = profile.by_concept.get("title") or profile.by_concept.get("symbol")
    units = {
        name: unit["unit"].rstrip("s")
        for name, (column, _) in chosen.items()
        if (unit := _HEADER_UNIT.search(table.headers[column]))
    }
    drafts = []
    for row in table.rows:
        if row[0].text and _TOTAL.match(row[0].text):
            continue
        data: dict[str, Any] = {}
        scores: dict[str, float] = {}
        for fp in profile.fields:
            if fp.name not in chosen:
                continue
            column, score = chosen[fp.name]
            cell = row[column]
            raw = (
                cell.link
                if fp.kind in (FieldType.URL, FieldType.IMAGE) and cell.link
                else cell.link[7:]
                if fp.kind is FieldType.EMAIL and cell.link.lower().startswith("mailto:")
                else cell.text
            )
            number = fp.kind in (FieldType.NUMBER, FieldType.CURRENCY) and any(c.isdigit() for c in raw)
            if number and fp.name in units and not any(c.isalpha() for c in raw):
                raw = f"{raw} {units[fp.name]}"
            value = fit(fp, raw, base, labelled=True)
            if value not in (None, "", []):
                data[fp.name], scores[fp.name] = tidy(value), score
        if base and title and title.name in chosen:
            link = absolute_url(row[chosen[title.name][0]].link, base) or next(
                (u for cell in row if (u := absolute_url(cell.link, base))), None
            )
            if link and url and url.name not in data:
                data[url.name], scores[url.name] = link, 0.8 if url.concept == "url" else 0.5
            if link and not (url and url.concept == "url" and data.get(url.name) == link):
                data["_url"] = link
        confidence = judge(profile, scores)
        if confidence:
            drafts.append(RecordDraft(profile.spec.entity, data, method, confidence))
    return drafts


def extract_table_rows(
    doc: PageDocument, known: SchemaSpec | None = None, base: str = ""
) -> list[RecordDraft]:
    """Every row of every table as it stands. Tables that fit the `known` schema are left out: their rows are records already."""
    profile = compile_schema(known) if known else None
    drafts: list[RecordDraft] = []
    seen = set()  # pages often hold the same table twice, for wide and for narrow screens
    for number, grid in enumerate(read_grids(doc), 1):
        fitting = read_table(grid, profile) if profile else None
        if profile and fitting and not fitting.vertical and schema_drafts(fitting, profile, base):
            continue
        table = read_table(grid)
        if table:
            content = (tuple(table.headers), tuple(tuple(cell.text for cell in row) for row in table.rows))
            if content in seen:
                continue
            seen.add(content)
            drafts += row_drafts(table, number)
        if len(drafts) >= MAX_ROWS:
            break
    return drafts


def extract_table_records(
    doc: PageDocument, schema: SchemaSpec, base: str
) -> tuple[list[RecordDraft], list[Node]]:
    """Schema records from the tables whose headers match, and the elements they came from. Key-value tables belong to the detail page."""
    profile = compile_schema(schema)
    drafts: list[RecordDraft] = []
    nodes: list[Node] = []
    for grid in read_grids(doc, layout=True):
        table = read_table(grid, profile)
        if not table or table.vertical:
            continue
        found = schema_drafts(table, profile, base)
        if found:
            drafts += found
            if grid.context:
                nodes.append(grid.context)
    return drafts, nodes
