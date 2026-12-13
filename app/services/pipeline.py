"""Orchestrate discovery, parsing, extraction, validation, matching, review, and JSON output."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from app.config import EVALUATION_DIR, OUTPUT_DIR, RFQ_DIR, RFQ_FILES, ensure_directories
from app.parsers import parse_document
from app.parsers.common import ParsedDocument
from app.schemas.rfq import RFQLine, RFQOutput
from app.services.catalog import Customer, find_customer, load_customers
from app.services.confidence_service import apply_confidence
from app.services.extraction_service import extract_rfq
from app.services.matching_service import MatchingCatalog, match_extraction
from app.services.validation_service import validate_lines

OUTPUT_NAMES = {
    "rfq_01_email.txt": "rfq_01_email.json",
    "rfq_02_clearwater.pdf": "rfq_02_clearwater.json",
    "rfq_03_tricounty.xlsx": "rfq_03_tricounty.json",
    "rfq_04_handwritten.png": "rfq_04_handwritten.json",
    "rfq_05_forwarded_chain.txt": "rfq_05_forwarded_chain.json",
    "rfq_06_messy.txt": "rfq_06_messy.json",
}
SUPPORTED_SUFFIXES = {
    ".txt": "email",
    ".eml": "email",
    ".pdf": "pdf",
    ".xlsx": "excel",
    ".xlsm": "excel",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".gif": "image",
    ".webp": "image",
    ".tif": "image",
    ".tiff": "image",
}
LINE_FIELDS = (
    "line",
    "as_written",
    "quantity",
    "unit",
    "ridgeline_part_number",
    "match_method",
    "confidence",
    "needs_review",
    "flags",
    "note",
)
PRICE_KEYS = frozenset({"list_price", "price", "unit_price", "extended_price", "amount", "cost"})


@dataclass
class PipelineResult:
    """One processed RFQ and the JSON path written for it."""

    source: Path
    output: Optional[Path]
    rfq_id: str
    detected_format: str
    output_data: Optional[dict] = None
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def discover_rfq_files(rfq_dir: Path = RFQ_DIR) -> list[Path]:
    """Return the assessment RFQ files in a stable order."""
    discovered: list[Path] = []
    for filename in RFQ_FILES:
        path = rfq_dir / filename
        if path.is_file():
            discovered.append(path)
    if discovered:
        return discovered
    if not rfq_dir.is_dir():
        return []
    return sorted(
        path
        for path in rfq_dir.iterdir()
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    )


def detect_format(path: Path) -> str:
    """Detect the document format from the file suffix."""
    return SUPPORTED_SUFFIXES.get(path.suffix.lower(), "unknown")


def process_rfq(
    path: Path,
    catalog: Optional[MatchingCatalog] = None,
    customers: Optional[list[Customer]] = None,
) -> tuple[RFQOutput, str, list[str]]:
    """Parse, extract, validate, match, and review one RFQ."""
    notes: list[str] = []
    detected = detect_format(path)
    document = parse_document(path)
    notes.append(f"detected format {detected}; parser format {document.source_format}; status {document.status}")

    extracted = extract_rfq(document, path.stem)
    validated_extract = validate_lines(extracted.lines, extracted.descriptions)
    extracted.lines = validated_extract.lines
    if validated_extract.errors:
        notes.append(f"{len(validated_extract.errors)} extraction validation issues kept for review")

    store = catalog or MatchingCatalog()
    matched = match_extraction(extracted, store)
    matched = [_apply_catalog_unit(line, store) for line in matched]
    validated_match = validate_lines(matched, extracted.descriptions)
    reviewed = apply_confidence(validated_match.lines)
    lines = [_renumber(line, index) for index, line in enumerate(reviewed.lines, start=1)]
    if not lines:
        lines = [
            RFQLine(
                line=1,
                as_written=path.name,
                needs_review=True,
                flags=["needs_human_review", "unparsed"],
                note="No request lines could be extracted from this RFQ.",
            )
        ]

    customer_id, customer_name = identify_customer(document, extracted.non_item_rows, customers)
    notes.append(f"customer_id={customer_id}")
    output = RFQOutput(
        rfq_id=path.stem,
        customer_id=customer_id,
        customer_name=customer_name,
        lines=lines,
        non_item_rows=list(extracted.non_item_rows),
    )
    return output, detected, notes


def identify_customer(
    document: ParsedDocument,
    non_item_rows: list[str],
    customers: Optional[list[Customer]] = None,
) -> tuple[Optional[str], Optional[str]]:
    """Identify a customer from document text and keep only a catalog identity."""
    catalog = customers if customers is not None else load_customers()
    search_text = " ".join(
        [
            document.text,
            " ".join(document.headers.values()),
            " ".join(document.context),
            " ".join(document.later_instructions),
            " ".join(non_item_rows),
        ]
    )
    customer_id, customer_name = find_customer(search_text, catalog)
    if customer_id is None:
        return None, None
    known = {customer.customer_id: customer.name for customer in catalog}
    if customer_id not in known:
        return None, None
    return customer_id, known[customer_id]


def write_outputs(rfq_dir: Path = RFQ_DIR, output_dir: Path = OUTPUT_DIR) -> list[Path]:
    """Process discovered RFQs and write one deterministic JSON file per source."""
    return [result.output for result in run_pipeline(rfq_dir, output_dir) if result.output is not None]


def run_pipeline(rfq_dir: Path = RFQ_DIR, output_dir: Path = OUTPUT_DIR) -> list[PipelineResult]:
    """Run the full quote-desk pipeline without reading answer keys or writing prices."""
    ensure_directories()
    rfq_dir = rfq_dir.resolve()
    output_dir = output_dir.resolve()
    if output_dir == rfq_dir:
        raise ValueError("output directory must not be the RFQ source directory")
    output_dir.mkdir(parents=True, exist_ok=True)

    sources = discover_rfq_files(rfq_dir)
    before = {path: _digest(path) for path in sources}
    catalog = MatchingCatalog()
    customers = load_customers()
    results: list[PipelineResult] = []

    for source in sources:
        result = PipelineResult(
            source=source,
            output=None,
            rfq_id=source.stem,
            detected_format=detect_format(source),
        )
        try:
            output, detected, notes = process_rfq(source, catalog, customers)
            result.detected_format = detected
            result.notes.extend(notes)
            payload = _deterministic_payload(output)
            target = _output_path(source, output_dir)
            _assert_safe_target(source, target, rfq_dir)
            target.write_text(json.dumps(payload, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
            result.output = target
            result.output_data = payload
        except Exception as exc:
            result.errors.append(f"{source.name}: {exc}")
            fallback = _fallback_output(source, str(exc))
            target = _output_path(source, output_dir)
            _assert_safe_target(source, target, rfq_dir)
            payload = _deterministic_payload(fallback)
            target.write_text(json.dumps(payload, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
            result.output = target
            result.output_data = payload
        results.append(result)

    for path, digest in before.items():
        if _digest(path) != digest:
            raise RuntimeError(f"source file changed during processing: {path.name}")

    _write_pipeline_log(results)
    return results


def inspect_outputs(output_dir: Path = OUTPUT_DIR, results: Optional[list[PipelineResult]] = None) -> list[str]:
    """Check generated outputs for required files and fields. Does not read answer keys."""
    findings: list[str] = []
    expected = [OUTPUT_NAMES[name] for name in RFQ_FILES]
    present = sorted(path.name for path in output_dir.glob("rfq_*.json"))
    for name in expected:
        path = output_dir / name
        if not path.is_file():
            findings.append(f"missing output file: {name}")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            findings.append(f"{name}: invalid JSON ({exc})")
            continue
        findings.extend(_inspect_output(name, data))
    extras = [name for name in present if name not in expected]
    if extras:
        findings.append("unexpected output files: " + ", ".join(extras))
    if results:
        for result in results:
            findings.extend(f"{result.source.name}: {error}" for error in result.errors)
        written = [result.output.name for result in results if result.output is not None]
        if len(written) != len(set(written)):
            findings.append("pipeline wrote more than one JSON for the same RFQ")
        if len(written) != 6:
            findings.append(f"expected 6 output files, wrote {len(written)}")
    return findings


def _inspect_output(name: str, data: object) -> list[str]:
    findings: list[str] = []
    if not isinstance(data, dict):
        return [f"{name}: top-level value must be an object"]
    for key in ("rfq_id", "customer_id", "lines"):
        if key not in data:
            findings.append(f"{name}: missing {key}")
    if data.get("rfq_id") != name[: -len(".json")]:
        findings.append(f"{name}: rfq_id does not match the output file name")
    if _contains_price(data):
        findings.append(f"{name}: output contains a price field")
    lines = data.get("lines")
    if not isinstance(lines, list) or not lines:
        findings.append(f"{name}: lines must be a non-empty array")
        return findings
    for index, line in enumerate(lines, start=1):
        if not isinstance(line, dict):
            findings.append(f"{name}: line {index} is not an object")
            continue
        for field_name in LINE_FIELDS:
            if field_name not in line:
                findings.append(f"{name}: line {index} missing {field_name}")
        if line.get("line") != index:
            findings.append(f"{name}: line {index} is out of sequence")
        if not isinstance(line.get("as_written"), str) or not line.get("as_written"):
            findings.append(f"{name}: line {index} is missing the original description")
        if _contains_price(line):
            findings.append(f"{name}: line {index} contains a price field")
    return findings


def _apply_catalog_unit(line: RFQLine, catalog: MatchingCatalog) -> RFQLine:
    """Use the catalog selling unit when the request omitted a unit or used PAIL."""
    if not line.ridgeline_part_number:
        return line
    product = catalog.by_part.get(line.ridgeline_part_number)
    if product is None:
        return line
    unit = line.unit
    note = line.note
    if unit == "PAIL" and product.unit == "EA":
        unit = "EA"
        mapping = "Customer unit PAIL maps to Ridgeline unit EA (one 5 gallon pail)."
        note = f"{note} {mapping}" if note else mapping
    elif unit is None:
        unit = product.unit
    return line.model_copy(update={"unit": unit, "note": note})


def _renumber(line: RFQLine, index: int) -> RFQLine:
    if line.line == index:
        return line
    return line.model_copy(update={"line": index})


def _deterministic_payload(output: RFQOutput) -> dict:
    payload = output.to_output_dict()
    for line in payload.get("lines") or []:
        quantity = line.get("quantity")
        if isinstance(quantity, float) and quantity.is_integer():
            line["quantity"] = int(quantity)
        confidence = line.get("confidence")
        if isinstance(confidence, float):
            line["confidence"] = round(confidence, 2)
    return payload


def _output_path(source: Path, output_dir: Path) -> Path:
    name = OUTPUT_NAMES.get(source.name, f"{source.stem}.json")
    return output_dir / name


def _assert_safe_target(source: Path, target: Path, rfq_dir: Path) -> None:
    resolved = target.resolve()
    if resolved == source.resolve():
        raise ValueError(f"refusing to overwrite source file {source.name}")
    if resolved.parent == rfq_dir.resolve():
        raise ValueError("refusing to write output into the RFQ source directory")
    if "answer_key" in resolved.parts:
        raise ValueError("refusing to write output into the answer key directory")


def _fallback_output(source: Path, reason: str) -> RFQOutput:
    return RFQOutput(
        rfq_id=source.stem,
        customer_id=None,
        customer_name=None,
        lines=[
            RFQLine(
                line=1,
                as_written=source.name,
                needs_review=True,
                flags=["needs_human_review", "unparsed"],
                note=f"RFQ processing failed and the line was kept for review: {reason}",
            )
        ],
        non_item_rows=[],
    )


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _contains_price(value: object) -> bool:
    if isinstance(value, dict):
        if PRICE_KEYS & set(value):
            return True
        return any(_contains_price(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_price(item) for item in value)
    return False


def _write_pipeline_log(results: list[PipelineResult]) -> None:
    EVALUATION_DIR.mkdir(parents=True, exist_ok=True)
    lines = ["RFQ pipeline log"]
    for result in results:
        lines.append("")
        lines.append(
            f"{result.source.name} format={result.detected_format} output={result.output.name if result.output else None}"
        )
        lines.extend(f"  {note}" for note in result.notes)
        lines.extend(f"  error: {error}" for error in result.errors)
        if result.output_data:
            lines.append(
                f"  rfq_id={result.output_data.get('rfq_id')} customer_id={result.output_data.get('customer_id')} "
                f"lines={len(result.output_data.get('lines') or [])}"
            )
            for line in result.output_data.get("lines") or []:
                lines.append(
                    f"  line {line.get('line')}: {line.get('as_written')!r} qty={line.get('quantity')} "
                    f"unit={line.get('unit')} part={line.get('ridgeline_part_number')} "
                    f"method={line.get('match_method')} confidence={line.get('confidence')} "
                    f"review={line.get('needs_review')} flags={line.get('flags')}"
                )
    (EVALUATION_DIR / "pipeline_log.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
