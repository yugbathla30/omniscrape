"""Office files, PDFs and files that are broken on purpose."""

import io
import zipfile

import pytest

from omniscrape.contracts import FieldSpec, SchemaSpec
from omniscrape.enums import ErrorClass
from omniscrape.errors import ExtractionError
from omniscrape.extraction.documents import document_kind, extract_document, is_document_url

ROWS = [["Symbol", "Company", "Price"], ["AAPL", "Apple Inc.", 191.45], ["MSFT", "Microsoft", 402.1]]


def pdf(encrypt=None) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    out = io.BytesIO()
    table = Table(ROWS, style=TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    SimpleDocTemplate(out, pagesize=A4, title="Quarterly report", author="Acme", encrypt=encrypt).build(
        [Paragraph("Shares closed higher on Tuesday.", getSampleStyleSheet()["BodyText"]), table]
    )
    return out.getvalue()


def xlsx() -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    book.active.title = "Prices"
    for row in ROWS:
        book.active.append(row)
    book.create_sheet("Empty")
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def docx() -> bytes:
    from docx import Document

    doc = Document()
    doc.core_properties.title = "Brief"
    doc.add_paragraph("Shares closed higher on Tuesday.")
    table = doc.add_table(rows=0, cols=3)
    for row in ROWS:
        for cell, value in zip(table.add_row().cells, row, strict=True):
            cell.text = str(value)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def pptx() -> bytes:
    from pptx import Presentation

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Outlook"
    slide.placeholders[1].text = "Shares closed higher on Tuesday."
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


@pytest.mark.parametrize(
    ("name", "build", "tables"),
    [
        ("report.pdf", pdf, True),
        ("prices.xlsx", xlsx, True),
        ("brief.docx", docx, True),
        ("outlook.pptx", pptx, False),
    ],
)
def test_text_tables_and_metadata(name, build, tables):
    drafts = extract_document(f"https://x.example/{name}", "", build(), None)
    document = drafts[0].data
    assert drafts[0].record_type == "document"
    assert "Apple" in document["text"] or "Shares closed higher" in document["text"]
    rows = [d.data for d in drafts if d.record_type == "table_row"]
    assert bool(rows) is tables
    if tables:
        assert [r["Symbol"] for r in rows] == ["AAPL", "MSFT"] and float(rows[0]["Price"]) == 191.45


def test_tables_fill_the_requested_fields():
    wanted = SchemaSpec(
        entity="stock",
        fields=[
            FieldSpec(name="ticker", required=True),
            FieldSpec(name="name"),
            FieldSpec(name="last_price", type="number"),
        ],
    )
    records = [
        d.data
        for d in extract_document("https://x.example/p.xlsx", "", xlsx(), wanted)
        if d.record_type == "stock"
    ]
    assert [(r["ticker"], r["name"], float(r["last_price"])) for r in records] == [
        ("AAPL", "Apple Inc.", 191.45),
        ("MSFT", "Microsoft", 402.1),
    ]


def bomb() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/worksheets/sheet1.xml", b"0" * (600 * 1024 * 1024))
    return out.getvalue()


@pytest.mark.parametrize("name", ["a.pdf", "a.xlsx", "a.docx", "a.pptx"])
@pytest.mark.parametrize("body", [b"", b"not what it says", b"PK\x03\x04 broken", b"%PDF-1.7 broken"])
def test_damaged_files_give_a_clear_error(name, body):
    with pytest.raises(ExtractionError) as caught:
        extract_document(f"https://x.example/{name}", "", body, None)
    assert caught.value.error_class in (ErrorClass.PARSE_ERROR, ErrorClass.UNSUPPORTED_CONTENT)


def test_encrypted_pdf_and_zip_bomb():
    with pytest.raises(ExtractionError) as caught:
        extract_document("https://x.example/a.pdf", "application/pdf", pdf(encrypt="secret"), None)
    assert caught.value.error_class in (
        ErrorClass.AUTH_REQUIRED,
        ErrorClass.PARSE_ERROR,
        ErrorClass.UNSUPPORTED_CONTENT,
    )
    with pytest.raises(ExtractionError) as caught:
        extract_document("https://x.example/a.xlsx", "", bomb(), None)
    assert caught.value.error_class in (ErrorClass.TOO_LARGE, ErrorClass.PARSE_ERROR)


def test_kinds():
    assert is_document_url("https://x.example/a/report.PDF?download=1") and not is_document_url(
        "https://x.example/pdf"
    )
    assert document_kind("https://x.example/download", "application/pdf") == "pdf"
