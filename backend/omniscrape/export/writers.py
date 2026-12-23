"""File formats. Every writer streams: it holds one batch of rows, never the whole export."""

from __future__ import annotations

import csv
import re
import sqlite3
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from omniscrape.enums import ExportFormat
from omniscrape.export.table import MAX_BIGINT, Cell, Column, ColumnType, dump_json, sql_names

_PLAIN_NUMBER = re.compile(r"[+-]?(\d[\d,]*)?(\.\d+)?([eE][+-]?\d+)?\s*%?")
_FORMULA_START = ("=", "+", "-", "@", "＝", "＋", "－", "＠")


def starts_formula(text: str) -> bool:
    """Would a spreadsheet run this text? Plain numbers such as -12.5 are fine."""
    body = text.lstrip()
    return text.startswith(("\t", "\r")) or (
        body.startswith(_FORMULA_START)
        and not (_PLAIN_NUMBER.fullmatch(body) and any(c.isdigit() for c in body))
    )


class Writer(ABC):
    """Writes one file. `write` and `close` run in a worker thread."""

    def __init__(self, path: Path, columns: Sequence[Column], table: str):
        self.path, self.columns, self.table = path, columns, table

    @abstractmethod
    def write(self, rows: list[Any]) -> None: ...

    @abstractmethod
    def close(self) -> None:
        """Finish the file. Also called after a failure, so it must not assume that anything was written."""


# ---------------------------------------------------------------- nested formats: rows are dicts


class JsonLinesWriter(Writer):
    def __init__(self, path: Path, columns: Sequence[Column], table: str):
        super().__init__(path, columns, table)
        self.file = path.open("w", encoding="utf-8", newline="\n")

    def write(self, rows: list[dict[str, Any]]) -> None:
        self.file.writelines(f"{dump_json(row)}\n" for row in rows)

    def close(self) -> None:
        self.file.close()


class JsonWriter(JsonLinesWriter):
    """One array with one record per line, so large files stay readable and diffable."""

    def __init__(self, path: Path, columns: Sequence[Column], table: str):
        super().__init__(path, columns, table)
        self.started = False

    def write(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            self.file.write(f"{',' if self.started else '['}\n{dump_json(row)}")
            self.started = True

    def close(self) -> None:
        if not self.file.closed:
            self.file.write("\n]\n" if self.started else "[]\n")
        super().close()


# ---------------------------------------------------------------- tabular formats: rows are lists of cells


class CsvWriter(Writer):
    def __init__(self, path: Path, columns: Sequence[Column], table: str):
        super().__init__(path, columns, table)
        self.file = path.open("w", encoding="utf-8", newline="")
        self.csv = csv.writer(self.file)
        self.csv.writerow([self._cell(column.name) for column in columns])

    def write(self, rows: list[list[Cell]]) -> None:
        self.csv.writerows([self._cell(cell) for cell in row] for row in rows)

    def close(self) -> None:
        self.file.close()

    @staticmethod
    def _cell(value: Cell) -> object:
        match value:
            case bool():
                return "true" if value else "false"
            case datetime():
                return value.isoformat()
            case str() if starts_formula(value):
                return f"'{value}"
            case _:
                return value


class XlsxWriter(Writer):
    """Starts another sheet when one is full."""

    SHEET_ROWS = 1_048_576
    CELL_CHARS = 32_767
    CUT = " [cut: Excel cells hold 32,767 characters]"

    def __init__(self, path: Path, columns: Sequence[Column], table: str):
        super().__init__(path, columns, table)
        self.book = Workbook(write_only=True)
        self.sheets = 0
        self.closed = False
        self._new_sheet()

    def _new_sheet(self) -> None:
        self.sheets += 1
        self.sheet = self.book.create_sheet("Records" if self.sheets == 1 else f"Records {self.sheets}")
        self.sheet.freeze_panes = "A2"
        for position, column in enumerate(self.columns, start=1):
            self.sheet.column_dimensions[get_column_letter(position)].width = min(
                max(len(column.name) + 3, 14), 40
            )
        heading = [self._text(column.name) for column in self.columns]
        for cell in heading:
            cell.font = Font(bold=True)
        self.sheet.append(heading)
        self.used = 1

    def write(self, rows: list[list[Cell]]) -> None:
        for row in rows:
            if self.used >= self.SHEET_ROWS:
                self._new_sheet()
            self.sheet.append([self._cell(value) for value in row])
            self.used += 1

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.book.save(self.path)

    def _cell(self, value: Cell) -> object:
        match value:
            case bool() | None:
                return value
            case int() if abs(value) >= 10**15:  # Excel keeps 15 digits
                return self._text(str(value))
            case int() | float():
                return value
            case datetime():
                return self._text(value.isoformat())
            case _:
                return self._text(value)

    def _text(self, value: str) -> WriteOnlyCell:
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
        if len(value) > self.CELL_CHARS:
            value = value[: self.CELL_CHARS - len(self.CUT)] + self.CUT
        cell = WriteOnlyCell(self.sheet, value=value)
        cell.data_type = "s"  # openpyxl would make "=..." a formula
        if starts_formula(value):
            cell.quotePrefix = True  # stays text even when someone edits the cell
        return cell


class SqliteWriter(Writer):
    TYPES: dict[ColumnType, str] = {
        "text": "TEXT",
        "integer": "INTEGER",
        "number": "REAL",
        "boolean": "INTEGER",
        "json": "TEXT",
        "timestamp": "TEXT",
    }

    def __init__(self, path: Path, columns: Sequence[Column], table: str):
        super().__init__(path, columns, table)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        # The file is new and thrown away on failure, so it needs no journal.
        self.db.execute("pragma journal_mode = off")
        self.db.execute("pragma synchronous = off")
        names = [quote_name(name) for name in sql_names(column.name for column in columns)]
        fields = [f"{name} {self.TYPES[column.type]}" for name, column in zip(names, columns, strict=True)]
        self.db.execute(f"create table records ({', '.join(fields) or 'empty text'})")
        self.insert = f"insert into records values ({', '.join('?' * len(names))})"  # noqa: S608  (only placeholders)

    def write(self, rows: list[list[Cell]]) -> None:
        self.db.execute("begin")
        self.db.executemany(self.insert, ([self._cell(value) for value in row] for row in rows))
        self.db.execute("commit")

    def close(self) -> None:
        self.db.close()

    @staticmethod
    def _cell(value: Cell) -> object:
        if isinstance(value, datetime):
            return value.isoformat()
        return float(value) if isinstance(value, int) and abs(value) > MAX_BIGINT else value


POSTGRES_TYPES: dict[ColumnType, str] = {
    "text": "text",
    "integer": "bigint",
    "number": "numeric",
    "boolean": "boolean",
    "json": "jsonb",
    "timestamp": "timestamptz",
}


def quote_name(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def create_table_sql(table: str, columns: Sequence[Column]) -> str:
    names = sql_names(column.name for column in columns)
    fields = [
        f"  {quote_name(name)} {POSTGRES_TYPES[column.type]}"
        for name, column in zip(names, columns, strict=True)
    ]
    return f"create table {quote_name(table)} (\n" + ",\n".join(fields) + "\n)"


class PostgresFileWriter(Writer):
    """A script of INSERT statements in one transaction.

    INSERT rather than COPY on purpose: when a COPY fails to start, psql goes on to read its data lines as commands, and this
    data comes from other people's websites. Inside a quoted literal it can never be anything but data.
    """

    ROWS_PER_INSERT = 200

    def __init__(self, path: Path, columns: Sequence[Column], table: str):
        super().__init__(path, columns, table)
        self.file = path.open("w", encoding="utf-8", newline="\n")
        self.file.write(
            "-- Load with: psql <database url> -v ON_ERROR_STOP=1 -f <this file>\nset client_encoding = 'UTF8';\nset standard_conforming_strings = on;\nbegin;\n\n"
        )
        self.file.write(f"{create_table_sql(table, columns)};\n\n")

    def write(self, rows: list[list[Cell]]) -> None:
        for start in range(0, len(rows), self.ROWS_PER_INSERT):
            lines = (
                f"({', '.join(self._literal(value) for value in row)})"
                for row in rows[start : start + self.ROWS_PER_INSERT]
            )
            self.file.write(f"insert into {quote_name(self.table)} values\n" + ",\n".join(lines) + ";\n")

    def close(self) -> None:
        if not self.file.closed:
            self.file.write("\ncommit;\n")
        self.file.close()

    @staticmethod
    def _literal(value: Cell) -> str:
        match value:
            case None:
                return "null"
            case bool():
                return "true" if value else "false"
            case int() | float():
                return repr(value)
            case datetime():
                return f"'{value.isoformat()}'"
            case _:
                return "'" + value.replace("\0", "").replace("'", "''") + "'"


@dataclass(frozen=True, slots=True)
class FormatSpec:
    label: str
    extension: str
    media_type: str
    writer: type[Writer] | None  # None: rows go to a database instead of a file
    tabular: bool = True


FORMATS: dict[ExportFormat, FormatSpec] = {
    ExportFormat.CSV: FormatSpec("CSV", "csv", "text/csv; charset=utf-8", CsvWriter),
    ExportFormat.JSON: FormatSpec("JSON", "json", "application/json", JsonWriter, tabular=False),
    ExportFormat.JSONL: FormatSpec(
        "JSON Lines", "jsonl", "application/x-ndjson", JsonLinesWriter, tabular=False
    ),
    ExportFormat.XLSX: FormatSpec(
        "Excel", "xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", XlsxWriter
    ),
    ExportFormat.SQLITE: FormatSpec("SQLite", "sqlite", "application/vnd.sqlite3", SqliteWriter),
    ExportFormat.POSTGRES: FormatSpec("PostgreSQL script", "sql", "application/sql", PostgresFileWriter),
    ExportFormat.POSTGRES_TABLE: FormatSpec("PostgreSQL table", "", "", None),
}
