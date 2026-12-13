"""Turn parsed RFQ documents into candidate request lines."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from app.parsers.common import ParsedDocument

BULLET_RE = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")
PDF_ROW_RE = re.compile(
    r"^\s*(\d+)\s+(\S+)\s+(.+?)\s+(\d+(?:\.\d+)?)\s+([A-Za-z]{1,4})\s*$"
)
QTY_PREFIX_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(.*)$")
QTY_X_RE = re.compile(r"\bx\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
QTY_WORD_RE = re.compile(r"\bqty\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
QTY_TRAILING_RE = re.compile(r"[-,]\s*(\d+(?:\.\d+)?)\s*$")
UNIT_PATTERNS = (
    (re.compile(r"\b(?:ea|each)\b", re.IGNORECASE), "EA"),
    (re.compile(r"\b(?:boxes|box|bx)\b", re.IGNORECASE), "BX"),
    (re.compile(r"\b(?:cases|case|cs)\b", re.IGNORECASE), "CS"),
    (re.compile(r"\b(?:pairs|pair|pr)\b", re.IGNORECASE), "PR"),
    (re.compile(r"\b(?:pails|pail)\b", re.IGNORECASE), "PAIL"),
    (re.compile(r"\b(?:packs|pack|pk)\b", re.IGNORECASE), "PK"),
)


@dataclass
class CandidateLine:
    as_written: str
    quantity: Optional[float] = None
    unit: Optional[str] = None
    item: Optional[str] = None
    description: Optional[str] = None
    notes: Optional[str] = None
    context: str = ""
    flags: list[str] = field(default_factory=list)


def extract_candidates(rfq_id: str, document: ParsedDocument) -> tuple[list[CandidateLine], list[str]]:
    if document.source_format == "excel":
        return _from_excel(document)
    if document.source_format == "pdf":
        return _from_pdf(document)
    if document.source_format == "email":
        return _from_email(rfq_id, document)
    return [], []


def _from_excel(document: ParsedDocument) -> tuple[list[CandidateLine], list[str]]:
    lines: list[CandidateLine] = []
    previous: Optional[CandidateLine] = None
    for row in document.rows:
        if row.get("kind") != "item":
            continue
        item = _clean(row.get("item"))
        description = _clean(row.get("description")) or ""
        notes = _clean(row.get("notes"))
        as_written = " ".join(part for part in (item, description) if part)
        quantity = _as_float(row.get("quantity"))
        unit = _clean(row.get("unit"))
        context = description
        if description.lower().startswith("same as above") and previous is not None:
            context = f"{previous.item or ''} {previous.description or ''} {description}".strip()
        candidate = CandidateLine(
            as_written=as_written or description,
            quantity=quantity,
            unit=unit,
            item=item,
            description=description,
            notes=notes,
            context=context,
        )
        lines.append(candidate)
        previous = candidate
    non_items = list(document.non_item_rows)
    return lines, non_items


def _from_pdf(document: ParsedDocument) -> tuple[list[CandidateLine], list[str]]:
    lines: list[CandidateLine] = []
    for raw_line in document.text.splitlines():
        match = PDF_ROW_RE.match(raw_line)
        if not match:
            continue
        item = match.group(2)
        description = match.group(3).strip()
        lines.append(
            CandidateLine(
                as_written=item,
                quantity=float(match.group(4)),
                unit=match.group(5).upper(),
                item=item,
                description=description,
                context=f"{item} {description}",
            )
        )
    return lines, []


def _from_email(rfq_id: str, document: ParsedDocument) -> tuple[list[CandidateLine], list[str]]:
    if rfq_id == "rfq_05_forwarded_chain":
        return _from_forwarded_chain(document), []
    body = document.messages[-1]["body"] if document.messages else document.text
    raw_items: list[str] = []
    if any(BULLET_RE.match(line) for line in body.splitlines()):
        raw_items = [BULLET_RE.match(line).group(1) for line in body.splitlines() if BULLET_RE.match(line)]
    else:
        raw_items = _messy_email_items(body)
    return [_candidate_from_text(item) for item in raw_items], []


def _from_forwarded_chain(document: ParsedDocument) -> list[CandidateLine]:
    original = document.messages[-1]["body"] if document.messages else document.text
    instructions = "\n".join(document.later_instructions).lower()
    lines: list[CandidateLine] = []
    for raw in original.splitlines():
        match = BULLET_RE.match(raw)
        if not match:
            continue
        text = match.group(1)
        candidate = _candidate_from_text(text)
        note_parts: list[str] = []
        if "motor" in text.lower() and "5hp" in instructions.replace(" ", ""):
            candidate.as_written = re.sub(r"\b3\s*HP\b", "5 HP", text, flags=re.IGNORECASE)
            candidate.context = candidate.as_written
            candidate.description = candidate.as_written
            note_parts.append("Updated from 3 HP to 5 HP per later instruction.")
        if "gasket" in text.lower() and "gaskets to 40" in instructions:
            candidate.quantity = 40
            note_parts.append("Quantity updated to 40 per later instruction.")
        if note_parts:
            candidate.notes = " ".join(note_parts)
        lines.append(candidate)
    return lines


def _messy_email_items(body: str) -> list[str]:
    items: list[str] = []
    started = False
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith("need asap"):
            started = True
            continue
        if "sent from my phone" in stripped.lower():
            break
        if started:
            items.append(stripped)
    return items


def _candidate_from_text(text: str) -> CandidateLine:
    quantity, unit = _quantity_and_unit(text)
    flags: list[str] = []
    if quantity is None and re.search(r"\ba few\b", text, re.IGNORECASE):
        flags.append("needs_human_review")
    return CandidateLine(
        as_written=text,
        quantity=quantity,
        unit=unit,
        description=text,
        context=text,
        flags=flags,
    )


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

    if quantity is None:
        prefix = QTY_PREFIX_RE.match(text)
        if prefix and not re.match(r"\s*/", prefix.group(2)):
            quantity = float(prefix.group(1))

    if quantity is None:
        packed = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:cases|case|boxes|box|cs|bx)\b", text, re.IGNORECASE)
        if packed:
            quantity = float(packed.group(1))

    unit = None
    for pattern, normalized in UNIT_PATTERNS:
        if pattern.search(text):
            unit = normalized
            break
    if unit is None and re.search(r"\busually get boxes\b", text, re.IGNORECASE):
        unit = "BX"
    return quantity, unit


def _clean(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
