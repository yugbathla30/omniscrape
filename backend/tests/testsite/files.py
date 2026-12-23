"""Documents, pictures, sound and captions served by the demo site.

Everything is built in memory on first use with fixed dates, so the bytes are the same after a restart.
The one exception is assets/harbour-tour.mp4, a two second clip (see assets/README.md).
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
import zlib
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

from testsite.content import BERTH_FEES, FLOOD_COSTS, SITE_NAME, VISITORS

ASSETS = Path(__file__).parent / "assets"
FIXED_TIME = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)
AUTHOR = "Marguerite Ashdown"


# --------------------------------------------------------------------------- PDF


class _Pdf:
    """Just enough PDF 1.4 for text, ruled tables and document information."""

    def __init__(self) -> None:
        self.pages: list[list[str]] = []

    def page(self) -> None:
        self.pages.append([])

    def text(self, x: float, y: float, value: str, *, size: int = 11, bold: bool = False) -> None:
        escaped = value.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        self.pages[-1].append(f"BT /{'F2' if bold else 'F1'} {size} Tf {x:g} {y:g} Td ({escaped}) Tj ET")

    def line(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self.pages[-1].append(f"0.6 w {x1:g} {y1:g} m {x2:g} {y2:g} l S")

    def table(
        self, x: float, top: float, widths: list[float], rows: list[tuple[str, ...]], row_height: float = 22
    ) -> float:
        bottom = top - row_height * len(rows)
        for i in range(len(rows) + 1):
            self.line(x, top - i * row_height, x + sum(widths), top - i * row_height)
        edge = x
        for width in [0, *widths]:
            edge += width
            self.line(edge, top, edge, bottom)
        for r, row in enumerate(rows):
            left = x
            for width, cell in zip(widths, row, strict=True):
                self.text(left + 6, top - r * row_height - 15, cell, size=10, bold=r == 0)
                left += width
        return bottom

    def build(self, info: dict[str, str]) -> bytes:
        count = len(self.pages)
        kids = " ".join(f"{5 + i * 2} 0 R" for i in range(count))
        objects: list[bytes] = [
            b"<< /Type /Catalog /Pages 2 0 R /Lang (en-GB) >>",
            f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode(),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        ]
        for i, commands in enumerate(self.pages):
            stream = zlib.compress("\n".join(commands).encode("cp1252"), 9)
            objects.append(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {6 + i * 2} 0 R "
                "/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>".encode()
            )
            objects.append(
                f"<< /Length {len(stream)} /Filter /FlateDecode >>\nstream\n".encode()
                + stream
                + b"\nendstream"
            )
        objects.append(
            ("<< " + " ".join(f"/{key} ({value})" for key, value in info.items()) + " >>").encode("cp1252")
        )

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for number, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
        start = len(out)
        out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
        out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
        out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info {len(objects)} 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
        return bytes(out)


def report_pdf() -> bytes:
    pdf = _Pdf()
    pdf.page()
    pdf.text(56, 780, "Flood repair report", size=22, bold=True)
    pdf.text(56, 758, f"{SITE_NAME}, 20 November 2026", size=11)
    y = 722
    for line in (
        "On 17 October 2026 seawater entered the ground floor studios to a depth of 11 cm.",
        "Nobody was hurt. Six ground floor tenants lost working time, on average nine days each.",
        "This report lists what the repairs cost and what has been changed since.",
    ):
        pdf.text(56, y, line)
        y -= 17
    pdf.text(56, y - 14, "1. Costs", size=14, bold=True)
    total = sum(cost for _, _, cost in FLOOD_COSTS)
    rows = [
        ("Item", "Category", "Cost (GBP)"),
        *((item, kind, f"{cost:,}") for item, kind, cost in FLOOD_COSTS),
        ("Total", "", f"{total:,}"),
    ]
    y = pdf.table(56, y - 30, [230, 120, 110], rows)
    pdf.text(56, y - 34, "2. What has changed", size=14, bold=True)
    y -= 56
    for line in (
        "Sockets on the ground floor are now at least 90 cm above the floor.",
        "Fuse boards have moved to the first floor landing.",
        "The contact sheet is checked on the first day of every month.",
    ):
        pdf.text(56, y, f"\u2022 {line}")
        y -= 17
    pdf.text(500, 40, "Page 1 of 2", size=9)
    pdf.page()
    pdf.text(56, 780, "3. Visitors before and after the flood", size=14, bold=True)
    visitors = [
        ("Month", "Visitors", "Shop sales", "Workshops"),
        *((month, f"{a:,}", f"{b:,}", str(c)) for month, a, b, c in VISITORS),
    ]
    y = pdf.table(56, 760, [120, 100, 100, 100], visitors)
    pdf.text(56, y - 30, "Questions: office@tidewater-commons.example, +44 1632 960 114")
    pdf.text(500, 40, "Page 2 of 2", size=9)
    stamp = FIXED_TIME.strftime("D:%Y%m%d%H%M%SZ")
    return pdf.build(
        {
            "Title": "Flood repair report",
            "Author": AUTHOR,
            "Subject": "Repair costs after the October 2026 flood",
            "Keywords": "flood, repairs, costs",
            "Creator": SITE_NAME,
            "Producer": "Omniscrape demo site",
            "CreationDate": stamp,
            "ModDate": stamp,
        }
    )


# --------------------------------------------------------------------------- Office files, CSV and text


def _freeze_zip(data: bytes) -> bytes:
    """Office files are zip archives. Rewrite them with fixed timestamps so the bytes never change."""
    stamp = FIXED_TIME.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(data)) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for name in source.namelist():
            body = source.read(name)
            if name == "docProps/core.xml":
                body = re.sub(rb"(<dcterms:(created|modified)[^>]*>)[^<]*", rb"\g<1>" + stamp, body)
            target.writestr(zipfile.ZipInfo(name, FIXED_TIME.timetuple()[:6]), body, zipfile.ZIP_DEFLATED)
    return out.getvalue()


def brief_docx() -> bytes:
    from docx import Document

    doc = Document()
    doc.core_properties.author = AUTHOR
    doc.core_properties.title = "Brief for the new print room"
    doc.core_properties.keywords = "print room, brief"
    doc.core_properties.created = doc.core_properties.modified = FIXED_TIME.replace(tzinfo=None)
    doc.add_heading("Brief for the new print room", level=1)
    doc.add_paragraph(
        "The print room reopens in March 2027. We are looking for a builder who can fit a raised floor and keep two presses in the building while the work goes on."
    )
    doc.add_heading("What we need", level=2)
    for line in (
        "A floor 15 cm above the old one, rated for 900 kg per press",
        "Sockets at bench height",
        "A ramp with a gradient of 1 in 15 or gentler",
    ):
        doc.add_paragraph(line, style="List Bullet")
    doc.add_heading("Budget and dates", level=2)
    table = doc.add_table(rows=1, cols=3)
    table.style = "Table Grid"
    for cell, value in zip(table.rows[0].cells, ("Stage", "Finished by", "Budget"), strict=True):
        cell.text = value
    for row in (
        ("Design", "15 January 2027", "£2,500"),
        ("Floor and ramp", "12 February 2027", "£16,000"),
        ("Electrics", "26 February 2027", "£4,200"),
    ):
        for cell, value in zip(table.add_row().cells, row, strict=True):
            cell.text = value
    doc.add_paragraph("Send questions to office@tidewater-commons.example before 8 January 2027.")
    out = io.BytesIO()
    doc.save(out)
    return _freeze_zip(out.getvalue())


def workbook_xlsx() -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    book.properties.creator = AUTHOR
    book.properties.title = "Visitors and berths 2026"
    sheet = book.active
    sheet.title = "Visitors"
    sheet.append(["Month", "Visitors", "Shop sales", "Workshops"])
    for row in VISITORS:
        sheet.append(list(row))
    berths = book.create_sheet("Berth fees")
    berths.append(["Boat length", "Night", "Week", "Season", "Berths"])
    for row in BERTH_FEES:
        berths.append([*row[:-1], int(row[-1])])
    out = io.BytesIO()
    book.save(out)
    return _freeze_zip(out.getvalue())


def slides_pptx() -> bytes:
    from pptx import Presentation
    from pptx.util import Inches

    deck = Presentation()
    deck.core_properties.author = AUTHOR
    deck.core_properties.title = "Members' meeting, December 2026"
    title = deck.slides.add_slide(deck.slide_layouts[0])
    title.shapes.title.text = "Members' meeting"
    title.placeholders[1].text = f"{SITE_NAME}, December 2026"
    points = deck.slides.add_slide(deck.slide_layouts[1])
    points.shapes.title.text = "Three decisions tonight"
    points.placeholders[
        1
    ].text = "Reopen the print room in March\nBuy a second hammer drill\nKeep the oven lit twice a week"
    points.notes_slide.notes_text_frame.text = "Vote on the drill first, it is quick."
    figures = deck.slides.add_slide(deck.slide_layouts[5])
    figures.shapes.title.text = "Visitors since July"
    grid = figures.shapes.add_table(len(VISITORS) + 1, 3, Inches(1), Inches(2), Inches(8), Inches(3)).table
    for r, row in enumerate(
        [("Month", "Visitors", "Shop sales"), *((m, str(v), str(s)) for m, v, s, _ in VISITORS)]
    ):
        for c, value in enumerate(row):
            grid.cell(r, c).text = value
    out = io.BytesIO()
    deck.save(out)
    return _freeze_zip(out.getvalue())


def data_csv() -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(["sensor_id", "site", "measured_at", "temperature_c", "salinity_psu", "note"])
    sites = ("Slipway", "Outer buoy", 'Beach 4, "Shingle"', "Fuel dock")
    for n in range(24):
        note = "recalibrated, bucket test" if n % 8 == 7 else ""
        temperature = "" if n == 13 else f"{9.4 + (n * 7 % 11) / 10:.1f}"
        writer.writerow(
            [
                f"SM-{n % 4 + 1:02d}",
                sites[n % 4],
                f"2026-12-{1 + n // 4:02d}T{(n % 4) * 6:02d}:00:00Z",
                temperature,
                f"{31 + (n * 5 % 9) / 4:.2f}",
                note,
            ]
        )
    return out.getvalue().encode()


NOTES_TXT = """Members' meeting, 2 December 2026
Present: 34 members, 3 apologies

1. Print room
   The raised floor is agreed. Work starts in January and the room reopens in March.

2. Tool library
   The hammer drill is always out. A second one will cost about 140 pounds. Agreed.

3. Bread oven
   Two firing days a week until the end of March. Kwame offered to teach a sourdough class.

Next meeting: 6 January 2027, 19:00, in the net loft.
"""

README_MD = """# Bay sensor data

Readings from forty low-cost sensors in the bay, published every month by Saltmarsh Labs.

## Columns

| Column | Unit | Meaning |
|---|---|---|
| sensor_id | | SM-01 to SM-40 |
| measured_at | UTC | Time of the reading |
| temperature_c | °C | Water temperature, corrected |
| salinity_psu | PSU | Practical salinity |

## Known problems

- Empty temperature cells mean the sensor was out of the water.
- Readings are corrected on a straight line between two bucket tests.

Licence: free to use with attribution. Questions go to [the lab](mailto:data@saltmarsh.example).
"""


# --------------------------------------------------------------------------- pictures, sound, captions

PICTURES: dict[str, tuple[str, tuple[int, int], tuple[int, int, int], tuple[int, int, int]]] = {
    # file name: caption, size, sky colour, water colour
    "harbour-dawn.jpg": (
        "The harbour at dawn, seen from the net loft",
        (960, 540),
        (244, 190, 150),
        (45, 84, 110),
    ),
    "print-room.jpg": ("The old print room before the flood", (800, 600), (214, 205, 188), (110, 88, 66)),
    "slipway.jpg": ("Two dinghies on the slipway at low tide", (800, 533), (176, 205, 222), (58, 104, 116)),
    "site-plan.png": (
        "Plan of the yard with the six studio blocks",
        (640, 480),
        (238, 240, 236),
        (176, 198, 190),
    ),
    "logo.png": ("Tidewater Commons logo", (256, 256), (18, 60, 78), (240, 184, 92)),
}


def picture(name: str) -> bytes:
    from PIL import Image, ImageDraw
    from PIL.PngImagePlugin import PngInfo

    caption, (width, height), sky, water = PICTURES[name]
    image = Image.new("RGB", (width, height), sky)
    draw = ImageDraw.Draw(image)
    horizon = int(height * 0.58)
    draw.rectangle((0, horizon, width, height), fill=water)
    for i in range(6):  # sheds along the quay
        left = int(width * (0.05 + i * 0.15))
        top = horizon - int(height * (0.10 + (i * 37 % 11) / 100))
        shade = tuple(max(0, c - 40 - i * 8) for c in sky)
        draw.rectangle((left, top, left + int(width * 0.11), horizon), fill=shade)
        draw.polygon(
            [
                (left, top),
                (left + int(width * 0.055), top - int(height * 0.06)),
                (left + int(width * 0.11), top),
            ],
            fill=shade,
        )
    for i in range(9):  # ripples
        y = horizon + int((height - horizon) * (i + 1) / 10)
        draw.line(
            (width * (i * 13 % 7) // 10, y, width * (i * 13 % 7 + 3) // 10, y),
            fill=tuple(min(255, c + 30) for c in water),
            width=2,
        )
    out = io.BytesIO()
    if name.endswith(".png"):
        info = PngInfo()
        info.add_text("Title", caption)
        info.add_text("Author", "Bramble & Byte")
        image.save(out, "PNG", pnginfo=info, dpi=(144, 144))
        return out.getvalue()
    exif = Image.Exif()
    exif[0x010E] = caption  # ImageDescription
    exif[0x010F] = "Tidewater"  # Make
    exif[0x0110] = "TC-1"  # Model
    exif[0x013B] = "Marisol Penhallow"  # Artist
    exif[0x8298] = "2026 Tidewater Commons"  # Copyright
    details = exif.get_ifd(0x8769)
    details[0x9003] = "2026:10:03 06:41:12"  # DateTimeOriginal
    details[0x8827] = 200  # ISOSpeedRatings
    details[0x920A] = 35.0  # FocalLength
    image.save(out, "JPEG", quality=82, exif=exif)
    return out.getvalue()


def radio_mp3() -> bytes:
    """Three seconds of silence: an ID3v2.3 tag followed by empty MPEG-1 Layer III frames (128 kbit/s, 44.1 kHz)."""

    def frame(name: str, value: str) -> bytes:
        payload = b"\x01" + value.encode("utf-16")
        return name.encode() + len(payload).to_bytes(4, "big") + b"\x00\x00" + payload

    tags = b"".join(
        frame(name, value)
        for name, value in (
            ("TIT2", "Shop Radio, episode 12"),
            ("TPE1", "Tidewater Commons"),
            ("TALB", "Shop Radio"),
            ("TYER", "2026"),
            ("TRCK", "12"),
            ("TCON", "Podcast"),
        )
    )
    size = len(tags)
    syncsafe = bytes((size >> shift) & 0x7F for shift in (21, 14, 7, 0))
    silence = b"\xff\xfb\x90\x64" + bytes(413)  # 144 * 128000 // 44100 = 417 bytes per frame
    return b"ID3\x03\x00\x00" + syncsafe + tags + silence * 115


TOUR_VTT = """WEBVTT

1
00:00:00.000 --> 00:00:00.700
Welcome to Tidewater Commons.

2
00:00:00.700 --> 00:00:01.400
This was a boatyard for a hundred and ten years.

3
00:00:01.400 --> 00:00:02.000
<v Ingrid>Mind the step.</v>
"""


# --------------------------------------------------------------------------- registry

_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

DOCUMENTS: dict[str, tuple[str, Callable[[], bytes], str]] = {
    # file name: media type, builder, link text
    "report.pdf": ("application/pdf", report_pdf, "Flood repair report"),
    "data.csv": ("text/csv; charset=utf-8", data_csv, "Bay sensor readings, December"),
    "workbook.xlsx": (_XLSX, workbook_xlsx, "Visitors and berth fees"),
    "brief.docx": (_DOCX, brief_docx, "Brief for the new print room"),
    "slides.pptx": (_PPTX, slides_pptx, "Slides from the members' meeting"),
    "notes.txt": ("text/plain; charset=utf-8", NOTES_TXT.encode, "Minutes, 2 December"),
    "readme.md": ("text/markdown; charset=utf-8", README_MD.encode, "About the sensor data"),
}

MEDIA: dict[str, tuple[str, Callable[[], bytes]]] = {
    **{
        name: ("image/png" if name.endswith(".png") else "image/jpeg", lambda name=name: picture(name))
        for name in PICTURES
    },
    "shop-radio-12.mp3": ("audio/mpeg", radio_mp3),
    "harbour-tour.mp4": ("video/mp4", (ASSETS / "harbour-tour.mp4").read_bytes),
    "harbour-tour.en.vtt": ("text/vtt; charset=utf-8", TOUR_VTT.encode),
}


@cache
def document(name: str) -> tuple[str, bytes]:
    media_type, build, _ = DOCUMENTS[name]
    return media_type, build()


@cache
def media(name: str) -> tuple[str, bytes]:
    media_type, build = MEDIA[name]
    return media_type, build()
