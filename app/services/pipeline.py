"""Run parsing, extraction, matching, and output writing for each RFQ."""

from __future__ import annotations

import json
from pathlib import Path

from app.config import OUTPUT_DIR, RFQ_DIR, RFQ_FILES, ensure_directories
from app.parsers import parse_document
from app.schemas.rfq import RFQLine, RFQOutput
from app.services.catalog import find_customer, load_cross_references, load_customers, load_products
from app.services.extract import extract_candidates
from app.services.match import match_line

OUTPUT_NAMES = {
    "rfq_01_email.txt": "rfq_01_email.json",
    "rfq_02_clearwater.pdf": "rfq_02_clearwater.json",
    "rfq_03_tricounty.xlsx": "rfq_03_tricounty.json",
    "rfq_04_handwritten.png": "rfq_04_handwritten.json",
    "rfq_05_forwarded_chain.txt": "rfq_05_forwarded_chain.json",
    "rfq_06_messy.txt": "rfq_06_messy.json",
}


def process_rfq(path: Path) -> RFQOutput:
    rfq_id = path.stem
    document = parse_document(path)
    if document.status == "unsupported" or path.suffix.lower() == ".png":
        return RFQOutput(
            rfq_id=rfq_id,
            customer_id=None,
            customer_name=None,
            lines=[
                RFQLine(
                    line=1,
                    as_written="handwritten image RFQ",
                    quantity=None,
                    unit=None,
                    ridgeline_part_number=None,
                    match_method=None,
                    confidence=None,
                    needs_review=True,
                    flags=["stub"],
                    note="Handwritten image requires manual preview. OCR was not performed.",
                )
            ],
            non_item_rows=[],
        )

    products = load_products()
    references = load_cross_references()
    customers = load_customers()
    candidates, non_item_rows = extract_candidates(rfq_id, document)
    lines = [
        match_line(index, candidate, products, references)
        for index, candidate in enumerate(candidates, start=1)
    ]
    if not lines:
        lines = [
            RFQLine(
                line=1,
                as_written=path.name,
                needs_review=True,
                flags=["needs_human_review"],
                note="No request lines could be extracted from this RFQ.",
            )
        ]

    search_text = " ".join(
        [
            document.text,
            " ".join(document.headers.values()),
            " ".join(document.context),
        ]
    )
    customer_id, customer_name = find_customer(search_text, customers)
    return RFQOutput(
        rfq_id=rfq_id,
        customer_id=customer_id,
        customer_name=customer_name,
        lines=lines,
        non_item_rows=non_item_rows,
    )


def write_outputs(rfq_dir: Path = RFQ_DIR, output_dir: Path = OUTPUT_DIR) -> list[Path]:
    ensure_directories()
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for filename in RFQ_FILES:
        source = rfq_dir / filename
        result = process_rfq(source)
        target = output_dir / OUTPUT_NAMES[filename]
        payload = result.to_output_dict()
        for line in payload["lines"]:
            quantity = line.get("quantity")
            if isinstance(quantity, float) and quantity.is_integer():
                line["quantity"] = int(quantity)
        target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        written.append(target)
    return written
