"""Basic checks for the format-specific RFQ parsers."""

from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import Workbook
from pypdf import PdfWriter

from app.parsers import email_parser, parse_document, parse_email, parse_excel, parse_image, parse_pdf

ROOT = Path(__file__).resolve().parent.parent
RFQ_DIR = ROOT / "rfqs"


def test_email_parser_reads_plain_text_headers_and_body() -> None:
    result = parse_email(RFQ_DIR / "rfq_01_email.txt")

    assert result.status == "ok"
    assert result.headers["From"].startswith("Luis Ortega")
    assert result.headers["Subject"] == "RFQ - bearings, belts, bolts"
    assert "20 ea 6204-2RS bearings" in result.text
    assert "Mesa Fabrication" in result.text
    assert result.messages[0]["role"] == "current"


def test_email_parser_keeps_forwarded_chain_and_later_instructions() -> None:
    result = parse_email(RFQ_DIR / "rfq_05_forwarded_chain.txt")

    assert result.status == "ok"
    assert len(result.messages) == 3
    assert result.messages[0]["headers"]["Subject"].startswith("FW:")
    assert any("5HP not 3" in item for item in result.later_instructions)
    assert any("bump the gaskets to 40" in item for item in result.later_instructions)
    assert "3 HP TEFC motor" in result.messages[-1]["body"]
    assert result.context


def test_email_parser_reads_messy_rfq() -> None:
    result = parse_email(RFQ_DIR / "rfq_06_messy.txt")

    assert result.status == "ok"
    assert result.headers["From"] == "dispatch@granitepeakmining.example"
    assert "NF-778812 x 4" in result.text


def test_email_parser_rejects_missing_wrong_type_and_malformed(tmp_path: Path) -> None:
    missing = parse_email(tmp_path / "missing.txt")
    assert missing.status == "error"
    assert "does not exist" in missing.errors[0]

    wrong = tmp_path / "rfq.pdf"
    wrong.write_text("From: buyer@example.com\n\nquote this", encoding="utf-8")
    wrong_type = parse_email(wrong)
    assert wrong_type.status == "error"
    assert "unsupported file type" in wrong_type.errors[0]

    malformed = tmp_path / "binary.txt"
    malformed.write_bytes(b"From: buyer@example.com\x00\x01binary")
    bad = parse_email(malformed)
    assert bad.status == "error"
    assert "malformed" in bad.errors[0]


def test_parser_rejects_oversized_answer_key_and_pricing_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(email_parser, "MAX_TEXT_BYTES", 20)
    oversized = tmp_path / "large.txt"
    oversized.write_text("From: buyer@example.com\n\n" + ("quote " * 20), encoding="utf-8")
    too_large = parse_email(oversized)
    assert too_large.status == "error"
    assert "too large" in too_large.errors[0]

    answer_dir = tmp_path / "answer_key"
    answer_dir.mkdir()
    secret = answer_dir / "rfq_01_email.json"
    secret.write_text("{}", encoding="utf-8")
    blocked = parse_document(secret)
    assert blocked.status == "error"
    assert "answer key" in blocked.errors[0]

    answer_text = answer_dir / "notes.txt"
    answer_text.write_text("From: buyer@example.com\n\nquoted answer", encoding="utf-8")
    blocked_text = parse_email(answer_text)
    assert blocked_text.status == "error"
    assert "answer key" in blocked_text.errors[0]

    pricing = tmp_path / "products.csv"
    pricing.write_text("part_number,list_price\nRL1,6.10\n", encoding="utf-8")
    blocked_pricing = parse_document(pricing)
    assert blocked_pricing.status == "error"
    assert "pricing" in blocked_pricing.errors[0]


def test_pdf_parser_extracts_pages_and_keeps_instruction_context() -> None:
    result = parse_pdf(RFQ_DIR / "rfq_02_clearwater.pdf")

    assert result.status == "ok"
    assert result.pages
    assert result.pages[0]["page"] == 1
    assert "APX-BB-6206ZZ" in result.text
    assert "Clearwater Bottling Co." in result.text
    assert result.headers.get("RFQ") == "CB-RFQ-2026-0418"
    assert any("Ship to" in item or "substitut" in item.lower() for item in result.later_instructions)
    assert result.ocr_performed is False


def test_pdf_parser_handles_empty_and_scanned_pages(tmp_path: Path) -> None:
    empty_path = tmp_path / "empty.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(empty_path)

    empty = parse_pdf(empty_path)
    assert empty.status == "ok"
    assert empty.pages[0]["empty"] is True
    assert any("empty" in warning for warning in empty.warnings)
    assert empty.ocr_performed is False

    scanned_path = tmp_path / "scanned.pdf"
    scanned_path.write_bytes(_scanned_pdf_bytes())
    scanned = parse_pdf(scanned_path)
    assert scanned.pages
    assert scanned.pages[0]["scanned"] is True
    assert scanned.ocr_performed is False
    assert any("OCR was not performed" in warning for warning in scanned.warnings)


def test_pdf_parser_returns_meaningful_errors(tmp_path: Path) -> None:
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\nthis is not a valid pdf")
    result = parse_pdf(broken)
    assert result.status == "error"
    assert result.errors
    assert "PDF" in result.errors[0]

    not_pdf = tmp_path / "plain.pdf"
    not_pdf.write_text("not a pdf", encoding="utf-8")
    malformed = parse_pdf(not_pdf)
    assert malformed.status == "error"
    assert "malformed" in malformed.errors[0]


def test_excel_parser_preserves_row_order_and_separates_delivery_notes() -> None:
    result = parse_excel(RFQ_DIR / "rfq_03_tricounty.xlsx")

    assert result.status == "ok"
    assert result.headers["item"] == "Item #"
    assert result.headers["description"] == "Desc."
    assert result.headers["quantity"] == "Qty"
    assert result.headers["unit"] == "UOM"

    item_rows = [row for row in result.rows if row["kind"] == "item"]
    assert [row["source_row"] for row in item_rows] == [5, 6, 7, 8, 9, 10, 11, 12]
    assert item_rows[0]["item"] == "NF-220418"
    assert item_rows[2]["description"] == 'same as above but 1/2"'
    assert item_rows[5]["unit"] == "PAIL"
    assert all("Deliver to Plant 2" not in str(row.get("description")) for row in item_rows)
    assert any("Deliver to Plant 2" in row for row in result.non_item_rows)
    assert "same spec as line 2" in result.later_instructions


def test_excel_parser_omits_pricing_columns_and_keeps_delivery_rows(tmp_path: Path) -> None:
    path = tmp_path / "quote.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "RFQ"
    sheet.append(["Item #", "Desc.", "Qty", "UOM", "Notes", "List Price"])
    sheet.append(["NF-1", "brass valve", 2, "EA", "rush", 12.5])
    sheet.append([None, "Deliver to dock 4 before noon.", None, None, None, None])
    workbook.save(path)

    result = parse_excel(path)
    assert result.status == "ok"
    item_rows = [row for row in result.rows if row["kind"] == "item"]
    assert len(item_rows) == 1
    assert "12.5" not in result.text
    assert "list_price" not in item_rows[0]
    assert any("pricing columns were omitted" in warning for warning in result.warnings)
    assert result.non_item_rows == ["Deliver to dock 4 before noon."]


def test_excel_parser_handles_malformed_files(tmp_path: Path) -> None:
    broken = tmp_path / "broken.xlsx"
    broken.write_bytes(b"PK\x03\x04not-a-workbook")
    result = parse_excel(broken)
    assert result.status == "error"
    assert result.errors
    assert "Excel" in result.errors[0] or "malformed" in result.errors[0]


def test_image_parser_is_an_intentional_preview_stub() -> None:
    result = parse_image(RFQ_DIR / "rfq_04_handwritten.png")

    assert result.status == "unsupported"
    assert result.needs_preview is True
    assert result.ocr_performed is False
    assert result.text == ""
    assert any("preview required" in warning.lower() for warning in result.warnings)
    assert any("OCR has not been performed" in warning for warning in result.warnings)
    assert result.metadata["width"] == 480
    assert result.metadata["height"] == 405


def test_image_parser_rejects_malformed_and_missing_files(tmp_path: Path) -> None:
    missing = parse_image(tmp_path / "missing.png")
    assert missing.status == "error"
    assert "does not exist" in missing.errors[0]

    fake = tmp_path / "fake.png"
    fake.write_bytes(b"not an image")
    malformed = parse_image(fake)
    assert malformed.status == "error"
    assert "malformed" in malformed.errors[0]


def _scanned_pdf_bytes() -> bytes:
    """Build a one-page PDF that contains an image and no extractable text."""
    image = b"\xff\x00\x00"
    objects = []

    def add(payload: bytes) -> None:
        objects.append(payload)

    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    add(
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 20 20] "
        b"/Resources << /XObject << /Im0 4 0 R >> >> /Contents 5 0 R >>"
    )
    add(
        b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
        b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Length 3 >>\nstream\n"
        + image
        + b"\nendstream"
    )
    content = b"q 20 0 0 20 0 0 cm /Im0 Do Q"
    add(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")

    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, payload in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii"))
        output.extend(payload)
        output.extend(b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    )
    return bytes(output)
