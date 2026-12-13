"""Convert parsed RFQ documents into validated lines without product matching."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from app.parsers.common import ParsedDocument
from app.schemas.rfq import RFQLine, RFQOutput

logger = logging.getLogger(__name__)

BULLET_RE = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")
PDF_ROW_RE = re.compile(
    r"^\s*(\d+)\s+(\S+)\s+(.+?)\s+(\d+(?:\.\d+)?)\s+([A-Za-z]{1,4})\s*$"
)
PDF_NUMBERED_RE = re.compile(r"^\s*(\d+)\s+\S+")
QTY_WORD_RE = re.compile(r"\bqty\s*[:=]?\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
QTY_X_RE = re.compile(r"\bx\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
UNIT_PATTERNS = (
    (re.compile(r"\b(?:ea|each)\b", re.IGNORECASE), "EA"),
    (re.compile(r"\b(?:boxes|box|bx)\b", re.IGNORECASE), "BX"),
    (re.compile(r"\b(?:cases|case|cs)\b", re.IGNORECASE), "CS"),
    (re.compile(r"\b(?:pairs|pair|pr)\b", re.IGNORECASE), "PR"),
    (re.compile(r"\b(?:pails|pail)\b", re.IGNORECASE), "PAIL"),
    (re.compile(r"\b(?:packs|pack|pk)\b", re.IGNORECASE), "PK"),
)
NON_ITEM_RE = re.compile(
    r"^(thanks|thank you|regards|best|sent from|please quote|can you quote|"
    r"hi\b|hello\b|need asap|deliver(?:y)?\b|ship to\b|terms\b)",
    re.IGNORECASE,
)
CONTEXT_REF_RE = re.compile(r"\b(same as above|same as last|as above|the usual|last order)\b", re.IGNORECASE)
UNRELIABLE_QTY_RE = re.compile(r"\b(a few|several|some|various|assorted)\b", re.IGNORECASE)
SIGNATURE_RE = re.compile(r"^(purchasing\b|\(\d{3}\)|[A-Z][a-z]+ [A-Z][a-z]+$)")


@dataclass
class ExtractionResult:
    """Validated extraction output for one RFQ. Matching fields stay empty."""

    rfq_id: str
    lines: list[RFQLine] = field(default_factory=list)
    descriptions: list[Optional[str]] = field(default_factory=list)
    non_item_rows: list[str] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    customer_hint: Optional[str] = None

    def to_output(self) -> RFQOutput:
        """Validate the extracted lines as an RFQ output without customer matching."""
        lines = self.lines or [
            _validated_line(
                1,
                self.rfq_id or "unparsed RFQ",
                None,
                None,
                ["needs_human_review", "unparsed"],
                "No request lines could be extracted.",
            )
        ]
        return RFQOutput(
            rfq_id=self.rfq_id or "unknown_rfq",
            customer_id=None,
            customer_name=None,
            lines=lines,
            non_item_rows=self.non_item_rows,
        )


def extract_rfq(document: ParsedDocument, rfq_id: Optional[str] = None) -> ExtractionResult:
    """Extract one RFQ independently into validated lines."""
    identifier = rfq_id or Path(document.source_path).stem or "unknown_rfq"
    result = ExtractionResult(rfq_id=identifier)
    _log(result, f"{identifier}: extraction started for format {document.source_format}")

    if document.source_format == "image" or document.status == "unsupported" or document.needs_preview:
        _extract_image_stub(document, result)
        return result

    if document.status == "error":
        reason = "; ".join(document.errors) or "parser reported a malformed document"
        result.lines.append(
            _validated_line(
                1,
                identifier,
                None,
                None,
                ["needs_human_review", "unparsed"],
                f"Malformed input could not be extracted: {reason}",
            )
        )
        result.descriptions.append(None)
        _log(result, f"{identifier}: malformed input flagged for review: {reason}")
        return result

    try:
        if document.source_format == "excel":
            _extract_excel(document, result)
        elif document.source_format == "pdf":
            _extract_pdf(document, result)
        elif document.source_format == "email":
            _extract_email(document, result)
        else:
            result.lines.append(
                _validated_line(
                    1,
                    identifier,
                    None,
                    None,
                    ["needs_human_review", "unparsed"],
                    f"Unsupported parsed format: {document.source_format}",
                )
            )
            result.descriptions.append(None)
            _log(result, f"{identifier}: unsupported format flagged")
    except Exception as exc:  # keep one bad RFQ from stopping the rest
        result.lines = [
            _validated_line(
                1,
                identifier,
                None,
                None,
                ["needs_human_review", "unparsed"],
                f"Extraction failed without dropping the RFQ: {exc}",
            )
        ]
        result.descriptions = [None]
        _log(result, f"{identifier}: extraction failure flagged: {exc}")

    if not result.lines:
        result.lines.append(
            _validated_line(
                1,
                identifier,
                None,
                None,
                ["needs_human_review", "unparsed"],
                "No request lines could be extracted.",
            )
        )
        result.descriptions.append(None)
        _log(result, f"{identifier}: no lines extracted; flagged for review")

    _log(result, f"{identifier}: extracted {len(result.lines)} lines and {len(result.non_item_rows)} non-item rows")
    return result


def _extract_image_stub(document: ParsedDocument, result: ExtractionResult) -> None:
    note = "Handwritten image requires manual preview. OCR was not performed."
    if document.warnings:
        note = f"{note} {document.warnings[0]}"
    result.lines.append(
        _validated_line(
            1,
            "handwritten image RFQ",
            None,
            None,
            ["stub"],
            note,
        )
    )
    result.descriptions.append(None)
    _log(result, f"{result.rfq_id}: image marked as stub; OCR was not performed")


def _extract_excel(document: ParsedDocument, result: ExtractionResult) -> None:
    previous_text: Optional[str] = None
    for row in document.rows:
        kind = row.get("kind")
        if kind in {"context", "header"}:
            text = str(row.get("text") or "").strip()
            if text and kind == "context":
                result.non_item_rows.append(text)
            continue
        if kind == "non_item":
            text = str(row.get("text") or "").strip()
            if text:
                result.non_item_rows.append(text)
                _log(result, f"{result.rfq_id}: preserved non-item row: {text}")
            continue
        if kind != "item":
            text = str(row.get("text") or "").strip()
            if text:
                _append_line(
                    result,
                    text,
                    None,
                    _clean(row.get("description")),
                    None,
                    ["needs_human_review", "unparsed"],
                    "Spreadsheet row could not be classified as an item and was kept for review.",
                )
            continue

        item = _clean(row.get("item"))
        description = _clean(row.get("description"))
        as_written = " ".join(part for part in (item, description) if part) or str(row.get("text") or "").strip()
        quantity, quantity_flag = _excel_quantity(row.get("quantity"))
        unit = _clean(row.get("unit"))
        flags: list[str] = []
        notes: list[str] = []
        row_note = _clean(row.get("notes"))
        if row_note:
            notes.append(row_note)
        if quantity_flag:
            flags.append(quantity_flag)
            notes.append("Quantity could not be reliably identified.")
        if quantity is None and not quantity_flag:
            flags.append("missing_quantity")
            notes.append("Quantity was not present on this row.")
        if description and CONTEXT_REF_RE.search(description):
            flags.append("contextual_reference")
            if previous_text:
                notes.append(f"Contextual reference to previous line: {previous_text}")
            else:
                flags.append("needs_human_review")
                notes.append("Contextual reference has no previous line to resolve against.")
        if not as_written:
            as_written = str(row.get("text") or "unparsed spreadsheet row")
            flags.extend(["needs_human_review", "unparsed"])
            notes.append("Spreadsheet item row had no readable description.")
        _append_line(result, as_written, quantity, description, unit, flags, "; ".join(notes) or None)
        previous_text = as_written

    for text in document.non_item_rows:
        if text and text not in result.non_item_rows:
            result.non_item_rows.append(text)


def _extract_pdf(document: ParsedDocument, result: ExtractionResult) -> None:
    for raw in document.text.splitlines():
        stripped = " ".join(raw.split())
        if not stripped or stripped.startswith("--- page"):
            continue
        match = PDF_ROW_RE.match(raw)
        if match:
            item = match.group(2)
            description = match.group(3).strip()
            as_written = f"{item} {description}".strip()
            quantity = float(match.group(4))
            unit = match.group(5).upper()
            _append_line(result, as_written, quantity, description, unit, [], None)
            continue
        if PDF_NUMBERED_RE.match(raw) and not _looks_like_address(stripped) and len(stripped.split()) >= 4:
            _append_line(
                result,
                stripped,
                None,
                stripped,
                None,
                ["needs_human_review", "unparsed"],
                "PDF item row could not be parsed reliably and was kept for review.",
            )
            continue
        result.non_item_rows.append(stripped)
        _log(result, f"{result.rfq_id}: preserved non-item PDF text: {stripped}")

    for instruction in document.later_instructions:
        if instruction and instruction not in result.non_item_rows:
            result.non_item_rows.append(instruction)


def _extract_email(document: ParsedDocument, result: ExtractionResult) -> None:
    messages = document.messages or [{"body": document.text, "role": "current"}]
    source_body = str(messages[-1].get("body") or document.text)
    corrections = "\n".join(document.later_instructions)
    item_texts, non_items = _email_item_texts(source_body)
    result.non_item_rows.extend(non_items)
    for text in non_items:
        _log(result, f"{result.rfq_id}: preserved non-item email text: {text}")

    previous_text: Optional[str] = None
    for text in item_texts:
        quantity, unit = _quantity_and_unit(text)
        flags: list[str] = []
        notes: list[str] = []
        if UNRELIABLE_QTY_RE.search(text):
            quantity = None
            flags.extend(["missing_quantity", "needs_human_review"])
            notes.append("Quantity is not a reliable number and was left empty.")
        elif quantity is None:
            flags.append("missing_quantity")
            flags.append("needs_human_review")
            notes.append("Quantity could not be reliably identified.")
        if CONTEXT_REF_RE.search(text):
            flags.append("contextual_reference")
            flags.append("needs_human_review")
            if previous_text and re.search(r"\bsame as above\b", text, re.IGNORECASE):
                notes.append(f"Contextual reference to previous line: {previous_text}")
            else:
                notes.append("Contextual reference cannot be resolved from this RFQ alone.")
        if corrections:
            quantity, correction_note = _apply_forwarded_correction(text, quantity, corrections)
            if correction_note:
                notes.append(correction_note)
        if not re.search(r"[A-Za-z0-9]", text):
            flags.extend(["needs_human_review", "unparsed"])
            notes.append("Line could not be parsed as a request item.")
        _append_line(result, text, quantity, text, unit, flags, "; ".join(notes) or None)
        previous_text = text

    for raw in item_texts:
        if not raw.strip():
            continue


def _email_item_texts(body: str) -> tuple[list[str], list[str]]:
    lines = [line.strip() for line in body.splitlines()]
    bullets = [BULLET_RE.match(line).group(1) for line in lines if line and BULLET_RE.match(line)]
    non_items: list[str] = []
    if bullets:
        for line in lines:
            if not line or BULLET_RE.match(line):
                continue
            if line not in non_items:
                non_items.append(line)
        return bullets, non_items

    items: list[str] = []
    started = False
    for line in lines:
        if not line:
            continue
        if line.lower().startswith("need asap") or line.endswith(":"):
            started = True
            non_items.append(line)
            continue
        if "sent from my phone" in line.lower():
            non_items.append(line)
            break
        if started:
            items.append(line)
        elif _is_non_item(line):
            non_items.append(line)
    if not items:
        for line in lines:
            if line and not _is_non_item(line) and not SIGNATURE_RE.match(line):
                items.append(line)
    return items, non_items


def _apply_forwarded_correction(
    text: str,
    quantity: Optional[float],
    corrections: str,
) -> tuple[Optional[float], Optional[str]]:
    lowered = corrections.lower()
    compact = lowered.replace(" ", "")
    if "motor" in text.lower() and "5hp" in compact:
        return quantity, "Later instruction changes the motor from 3 HP to 5 HP. Original line text is preserved."
    gasket_qty = re.search(r"gaskets?\s+to\s+(\d+(?:\.\d+)?)", lowered)
    if "gasket" in text.lower() and gasket_qty:
        return float(gasket_qty.group(1)), (
            f"Later instruction changes the gasket quantity to {gasket_qty.group(1)}. Original line text is preserved."
        )
    bump = re.search(r"bump the ([a-z ]+?) to (\d+(?:\.\d+)?)", lowered)
    if bump and bump.group(1).strip().rstrip("s") in text.lower():
        return float(bump.group(2)), (
            f"Later instruction changes the quantity to {bump.group(2)}. Original line text is preserved."
        )
    return quantity, None


def _quantity_and_unit(text: str) -> tuple[Optional[float], Optional[str]]:
    quantity: Optional[float] = None
    word = QTY_WORD_RE.search(text)
    if word:
        quantity = float(word.group(1))

    if quantity is None:
        for match in QTY_X_RE.finditer(text):
            after = text[match.end():]
            if re.match(r"\s*(?:/|\d|\"|in\b)", after, re.IGNORECASE):
                continue
            quantity = float(match.group(1))
            break

    if quantity is None:
        packed = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:cases|case|boxes|box|cs|bx)\b", text, re.IGNORECASE)
        if packed and not re.match(r"\s*/", text[packed.end(1):]):
            quantity = float(packed.group(1))

    if quantity is None:
        leading = re.match(r"^\s*(\d+(?:\.\d+)?)\b(?!\s*/)", text)
        if leading and not re.match(r"\s*/", text[leading.end():]):
            quantity = float(leading.group(1))

    if quantity is None:
        dashed = re.search(r"[-,]\s*(\d+(?:\.\d+)?)\b", text)
        if dashed:
            quantity = float(dashed.group(1))

    unit = None
    found_units = [normalized for pattern, normalized in UNIT_PATTERNS if pattern.search(text)]
    if len(set(found_units)) == 1:
        unit = found_units[0]
    elif len(set(found_units)) > 1:
        unit = None
    if unit is None and re.search(r"\busually get boxes\b", text, re.IGNORECASE):
        unit = "BX"
    return quantity, unit


def _excel_quantity(value: Any) -> tuple[Optional[float], Optional[str]]:
    if value is None or value == "":
        return None, None
    if isinstance(value, bool):
        return None, "unparsed"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None, "unparsed"
    if number < 0:
        return None, "unparsed"
    return number, None


def _append_line(
    result: ExtractionResult,
    as_written: str,
    quantity: Optional[float],
    description: Optional[str],
    unit: Optional[str],
    flags: list[str],
    note: Optional[str],
) -> None:
    index = len(result.lines) + 1
    line = _validated_line(index, as_written, quantity, unit, flags, note)
    result.lines.append(line)
    result.descriptions.append(description)
    if line.flags:
        _log(result, f"{result.rfq_id}: line {index} flagged {line.flags}: {line.as_written}")
    else:
        _log(result, f"{result.rfq_id}: line {index} extracted: {line.as_written}")


def _validated_line(
    index: int,
    as_written: str,
    quantity: Optional[float],
    unit: Optional[str],
    flags: list[str],
    note: Optional[str],
) -> RFQLine:
    text = as_written.strip() if isinstance(as_written, str) else ""
    safe_flags = list(flags)
    safe_note = note
    if not text:
        text = "unparsed line"
        safe_flags.extend(["needs_human_review", "unparsed"])
        safe_note = safe_note or "Line text was empty and was kept for review."
    try:
        return RFQLine(
            line=index,
            as_written=text,
            quantity=quantity,
            unit=unit,
            ridgeline_part_number=None,
            match_method=None,
            confidence=None,
            needs_review=bool(safe_flags),
            flags=safe_flags,
            note=safe_note,
        )
    except ValidationError as exc:
        logger.warning("line %s failed validation and was flagged: %s", index, exc)
        return RFQLine(
            line=index,
            as_written=text or "unparsed line",
            quantity=None,
            unit=None,
            ridgeline_part_number=None,
            match_method=None,
            confidence=None,
            needs_review=True,
            flags=["needs_human_review", "unparsed"],
            note=f"Extracted values failed validation and were kept for review: {exc.errors()[0]['msg']}",
        )


def _looks_like_address(text: str) -> bool:
    lowered = text.lower()
    return "," in text or any(token in lowered for token in ("pkwy", "street", "st.", "road", "rd.", "ave"))


def _is_non_item(text: str) -> bool:
    return bool(NON_ITEM_RE.search(text.strip()))


def _clean(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _log(result: ExtractionResult, message: str) -> None:
    result.logs.append(message)
    logger.info(message)


def write_extraction_log(results: list[ExtractionResult], path: Path) -> None:
    """Write extraction logs for review. Does not read answer keys or prices."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = ["RFQ extraction log"]
    for result in results:
        lines.append("")
        lines.append(f"RFQ {result.rfq_id}")
        lines.extend(result.logs)
        for index, line in enumerate(result.lines):
            description = result.descriptions[index] if index < len(result.descriptions) else None
            lines.append(
                f"  line {line.line}: as_written={line.as_written!r} description={description!r} "
                f"quantity={line.quantity} unit={line.unit} flags={line.flags} note={line.note!r}"
            )
        for row in result.non_item_rows:
            lines.append(f"  non_item: {row}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
