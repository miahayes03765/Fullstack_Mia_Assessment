"""Extraction service tests for context, corrections, missing quantities, and malformed input."""

from __future__ import annotations

import logging
from pathlib import Path

from app.parsers import parse_document, parse_email, parse_excel, parse_image, parse_pdf
from app.parsers.common import ParsedDocument, error_document
from app.services.extraction_service import extract_rfq, write_extraction_log

ROOT = Path(__file__).resolve().parent.parent
RFQ_DIR = ROOT / "rfqs"
LOG_PATH = ROOT / "evaluation" / "extraction_log.txt"


def test_email_extraction_preserves_order_text_quantity_and_unit() -> None:
    document = parse_email(RFQ_DIR / "rfq_01_email.txt")
    result = extract_rfq(document, "rfq_01_email")

    assert [line.line for line in result.lines] == [1, 2, 3, 4, 5]
    assert result.lines[0].as_written == "20 ea 6204-2RS bearings"
    assert result.lines[0].quantity == 20
    assert result.lines[0].unit == "EA"
    assert result.descriptions[0] == "20 ea 6204-2RS bearings"
    assert result.lines[2].quantity == 3
    assert result.lines[2].unit is None
    assert result.lines[3].quantity == 2
    assert result.lines[3].unit == "BX"
    assert all(line.ridgeline_part_number is None for line in result.lines)
    assert all(line.match_method is None for line in result.lines)
    assert all(line.confidence is None for line in result.lines)
    assert any("Mesa Fabrication" in row or "Thanks" in row or "Luis Ortega" in row for row in result.non_item_rows)


def test_contextual_reference_keeps_original_text_and_previous_line() -> None:
    document = parse_excel(RFQ_DIR / "rfq_03_tricounty.xlsx")
    result = extract_rfq(document, "rfq_03_tricounty")

    assert [line.as_written for line in result.lines][2] == 'same as above but 1/2"'
    reference = result.lines[2]
    assert "contextual_reference" in reference.flags
    assert reference.note is not None
    assert "NF-220420" in reference.note
    assert reference.quantity == 10
    assert reference.unit == "EA"
    assert any("Deliver to Plant 2" in row for row in result.non_item_rows)
    assert all("Deliver to Plant 2" not in line.as_written for line in result.lines)


def test_forwarded_email_corrections_update_quantity_and_keep_original_text() -> None:
    document = parse_email(RFQ_DIR / "rfq_05_forwarded_chain.txt")
    result = extract_rfq(document, "rfq_05_forwarded_chain")

    assert len(result.lines) == 3
    assert result.lines[0].as_written == "3 HP TEFC motor, 1800 rpm, 3 phase - qty 2"
    assert result.lines[0].quantity == 2
    assert result.lines[0].note is not None
    assert "5 HP" in result.lines[0].note
    assert result.lines[1].as_written == '2" flange gaskets 150# - qty 20'
    assert result.lines[1].quantity == 40
    assert result.lines[1].note is not None
    assert "40" in result.lines[1].note
    assert result.lines[2].quantity == 3
    assert result.lines[2].unit == "CS"


def test_missing_quantity_stays_null_and_is_flagged() -> None:
    document = parse_email(RFQ_DIR / "rfq_06_messy.txt")
    result = extract_rfq(document, "rfq_06_messy")

    gloves = next(line for line in result.lines if "nitrile gloves" in line.as_written)
    assert gloves.quantity is None
    assert gloves.unit == "BX"
    assert "missing_quantity" in gloves.flags
    assert gloves.needs_review is True

    rings = next(line for line in result.lines if "o-rings" in line.as_written)
    assert rings.quantity is None
    assert rings.unit is None
    assert "missing_quantity" in rings.flags
    assert rings.needs_review is True

    bearings = next(line for line in result.lines if "6205 bearings" in line.as_written)
    assert bearings.quantity == 24
    assert bearings.unit is None


def test_unparsed_line_is_flagged_and_not_removed() -> None:
    document = ParsedDocument(
        source_path="inline.txt",
        source_format="email",
        status="ok",
        text="- 4 EA widgets\n- ???\n- 2 boxes seals",
        messages=[{"body": "- 4 EA widgets\n- ???\n- 2 boxes seals", "role": "current"}],
    )
    result = extract_rfq(document, "inline_unparsed")

    assert len(result.lines) == 3
    assert result.lines[1].as_written == "???"
    assert "unparsed" in result.lines[1].flags
    assert result.lines[1].needs_review is True
    assert result.lines[0].quantity == 4
    assert result.lines[2].quantity == 2


def test_malformed_input_is_flagged_without_crashing() -> None:
    document = error_document("broken.pdf", "pdf", "PDF extraction failed: invalid structure")
    result = extract_rfq(document, "broken_pdf")

    assert len(result.lines) == 1
    assert result.lines[0].needs_review is True
    assert "unparsed" in result.lines[0].flags
    assert result.lines[0].quantity is None
    assert result.lines[0].note is not None
    assert "Malformed input" in result.lines[0].note
    assert result.lines[0].ridgeline_part_number is None


def test_image_stub_is_marked_without_inventing_lines() -> None:
    document = parse_image(RFQ_DIR / "rfq_04_handwritten.png")
    result = extract_rfq(document, "rfq_04_handwritten")

    assert len(result.lines) == 1
    assert result.lines[0].flags == ["stub"]
    assert result.lines[0].needs_review is True
    assert result.lines[0].quantity is None
    assert result.lines[0].unit is None
    assert result.lines[0].note is not None
    assert "OCR was not performed" in result.lines[0].note


def test_pdf_extraction_keeps_page_order_and_non_item_context() -> None:
    document = parse_pdf(RFQ_DIR / "rfq_02_clearwater.pdf")
    result = extract_rfq(document, "rfq_02_clearwater")

    assert len(result.lines) == 6
    assert result.lines[0].as_written.startswith("APX-BB-6206ZZ")
    assert result.lines[0].quantity == 12
    assert result.lines[0].unit == "EA"
    assert result.descriptions[0] == "Ball bearing 6206 ZZ shielded"
    assert [line.line for line in result.lines] == [1, 2, 3, 4, 5, 6]
    assert any("Ship to" in row for row in result.non_item_rows)


def test_each_rfq_is_processed_independently() -> None:
    first = extract_rfq(parse_email(RFQ_DIR / "rfq_01_email.txt"), "rfq_01_email")
    second = extract_rfq(parse_excel(RFQ_DIR / "rfq_03_tricounty.xlsx"), "rfq_03_tricounty")
    again = extract_rfq(parse_email(RFQ_DIR / "rfq_01_email.txt"), "rfq_01_email")

    assert first.lines[0].as_written == again.lines[0].as_written
    assert len(first.lines) == 5
    assert len(second.lines) == 8
    assert first.rfq_id != second.rfq_id


def test_extraction_logs_are_written_for_evaluation(caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.services.extraction_service")
    results = [
        extract_rfq(parse_document(RFQ_DIR / name), Path(name).stem)
        for name in (
            "rfq_01_email.txt",
            "rfq_02_clearwater.pdf",
            "rfq_03_tricounty.xlsx",
            "rfq_04_handwritten.png",
            "rfq_05_forwarded_chain.txt",
            "rfq_06_messy.txt",
        )
    ]
    write_extraction_log(results, LOG_PATH)

    assert LOG_PATH.is_file()
    text = LOG_PATH.read_text(encoding="utf-8")
    assert "rfq_01_email" in text
    assert "image marked as stub" in text
    assert "missing_quantity" in text or "flagged" in text
    assert any("extraction started" in message for message in caplog.messages)
    for result in results:
        assert result.logs
        output = result.to_output()
        assert output.rfq_id == result.rfq_id
        assert all(line.ridgeline_part_number is None for line in output.lines)


def test_extraction_service_does_not_read_answer_keys_or_prices() -> None:
    source = (ROOT / "app" / "services" / "extraction_service.py").read_text(encoding="utf-8")
    assert "answer_key" not in source
    assert "list_price" not in source
    assert "match_line" not in source
    assert "load_products" not in source
