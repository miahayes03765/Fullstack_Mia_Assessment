"""Excel RFQ parser that preserves row order and separates non-item notes."""

from __future__ import annotations

import re
from datetime import date, datetime, time
from typing import Any, Optional

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.parsers.common import (
    MAX_EXCEL_BYTES,
    ParsedDocument,
    PathLike,
    error_document,
    validate_input_file,
)

SOURCE_FORMAT = "excel"
ALLOWED_SUFFIXES = (".xlsx", ".xlsm")

HEADER_ALIASES = {
    "item": "item",
    "item#": "item",
    "item #": "item",
    "item no": "item",
    "item number": "item",
    "part": "item",
    "part#": "item",
    "part #": "item",
    "supplier part #": "item",
    "supplier part": "item",
    "desc": "description",
    "desc.": "description",
    "description": "description",
    "qty": "quantity",
    "quantity": "quantity",
    "uom": "unit",
    "unit": "unit",
    "units": "unit",
    "notes": "notes",
    "note": "notes",
}
PRICE_HEADERS = frozenset(
    {
        "price",
        "unit price",
        "list price",
        "list_price",
        "ext price",
        "extended price",
        "amount",
        "cost",
        "total",
    }
)
DELIVERY_RE = re.compile(
    r"\b(deliver(?:y| to)?|ship(?:ping)? to|dock|freight|bill to|attn:?)\b",
    re.IGNORECASE,
)


def parse_excel(path: PathLike) -> ParsedDocument:
    """Extract spreadsheet rows in order without treating delivery notes as items."""
    validated, failure = validate_input_file(path, SOURCE_FORMAT, ALLOWED_SUFFIXES, MAX_EXCEL_BYTES)
    if failure is not None or validated is None:
        return failure or error_document(path, SOURCE_FORMAT, "Excel validation failed")

    try:
        signature = validated.read_bytes()[:2]
    except OSError as exc:
        return error_document(validated, SOURCE_FORMAT, f"could not read file: {exc}")
    if signature != b"PK":
        return error_document(validated, SOURCE_FORMAT, "Excel file is malformed: content is not an xlsx workbook")

    try:
        workbook = load_workbook(filename=str(validated), data_only=True, read_only=True)
    except InvalidFileException as exc:
        return error_document(validated, SOURCE_FORMAT, f"Excel extraction failed: {exc}")
    except Exception as exc:
        return error_document(validated, SOURCE_FORMAT, f"Excel file is malformed: {exc}")

    try:
        return _parse_workbook(validated, workbook)
    except Exception as exc:
        return error_document(validated, SOURCE_FORMAT, f"Excel extraction failed: {exc}")
    finally:
        workbook.close()


def _parse_workbook(path: Any, workbook: Any) -> ParsedDocument:
    rows: list[dict[str, Any]] = []
    context: list[str] = []
    later_instructions: list[str] = []
    non_item_rows: list[str] = []
    warnings: list[str] = []
    headers: dict[str, str] = {}
    text_lines: list[str] = []
    omitted_price_columns = False

    for sheet in workbook.worksheets:
        sheet_rows = list(sheet.iter_rows(values_only=True))
        header_index, column_map, price_columns = _detect_header(sheet_rows)
        if price_columns:
            omitted_price_columns = True
        if header_index is None:
            warnings.append(f"sheet '{sheet.title}' has no recognizable column header row")
        else:
            labels = column_map.get("_labels") or {}
            if isinstance(labels, dict):
                headers.update({str(field_name): str(source_name) for field_name, source_name in labels.items()})

        for offset, raw_row in enumerate(sheet_rows):
            values = [_cell_value(value) for value in raw_row]
            if _row_is_blank(values):
                continue
            source_row = offset + 1
            display = _row_text(values, price_columns if header_index is not None else set())
            text_lines.append(display)

            if header_index is None or offset < header_index:
                context.append(display)
                rows.append(
                    {
                        "sheet": sheet.title,
                        "source_row": source_row,
                        "kind": "context",
                        "values": values,
                        "text": display,
                    }
                )
                continue
            if offset == header_index:
                rows.append(
                    {
                        "sheet": sheet.title,
                        "source_row": source_row,
                        "kind": "header",
                        "values": values,
                        "text": display,
                    }
                )
                continue

            mapped = _map_row(values, column_map, price_columns)
            kind = _classify_row(mapped, display)
            record = {
                "sheet": sheet.title,
                "source_row": source_row,
                "kind": kind,
                "item": mapped.get("item"),
                "description": mapped.get("description"),
                "quantity": mapped.get("quantity"),
                "unit": mapped.get("unit"),
                "notes": mapped.get("notes"),
                "text": display,
            }
            rows.append(record)
            if kind == "non_item":
                non_item_rows.append(display)
                context.append(display)
                if mapped.get("notes"):
                    later_instructions.append(str(mapped["notes"]))
            elif mapped.get("notes"):
                later_instructions.append(str(mapped["notes"]))

    if omitted_price_columns:
        warnings.append("pricing columns were omitted from the parser output")

    return ParsedDocument(
        source_path=str(path),
        source_format=SOURCE_FORMAT,
        status="ok",
        text="\n".join(text_lines),
        headers=headers,
        context=context,
        later_instructions=later_instructions,
        rows=rows,
        non_item_rows=non_item_rows,
        warnings=warnings,
        metadata={"filename": getattr(path, "name", str(path)), "row_count": len(rows)},
    )


def _detect_header(
    sheet_rows: list[tuple[Any, ...]],
) -> tuple[Optional[int], dict[Any, Any], set[int]]:
    for index, raw_row in enumerate(sheet_rows):
        labels = [_normalize_header(value) for value in raw_row]
        mapped = {
            column: HEADER_ALIASES[label]
            for column, label in enumerate(labels)
            if label in HEADER_ALIASES
        }
        if len(mapped) >= 2:
            price_columns = {
                column for column, label in enumerate(labels) if label in PRICE_HEADERS
            }
            source_names = {
                HEADER_ALIASES[label]: str(raw_row[column]).strip()
                for column, label in enumerate(labels)
                if label in HEADER_ALIASES and raw_row[column] is not None
            }
            column_map = dict(mapped)
            column_map_with_names = column_map
            # Keep both index mapping and original header labels.
            column_map_with_names["_labels"] = source_names  # type: ignore[assignment]
            return index, column_map_with_names, price_columns
    return None, {}, set()


def _map_row(
    values: list[Any],
    column_map: dict[Any, Any],
    price_columns: set[int],
) -> dict[str, Any]:
    mapped: dict[str, Any] = {}
    for column, field_name in column_map.items():
        if not isinstance(column, int) or column in price_columns:
            continue
        if column < len(values):
            mapped[str(field_name)] = values[column]
    return mapped


def _classify_row(mapped: dict[str, Any], display: str) -> str:
    quantity = mapped.get("quantity")
    if _has_quantity(quantity):
        return "item"
    description = str(mapped.get("description") or display)
    if DELIVERY_RE.search(description) or DELIVERY_RE.search(display):
        return "non_item"
    if mapped.get("item") in (None, "") and mapped.get("unit") in (None, "") and not _has_quantity(quantity):
        return "non_item"
    if mapped.get("description") or mapped.get("item"):
        return "item"
    return "non_item"


def _has_quantity(value: Any) -> bool:
    if value is None or value == "":
        return False
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    try:
        float(str(value).strip())
        return True
    except ValueError:
        return False


def _normalize_header(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).strip().lower().replace("_", " ").split())


def _cell_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    return value


def _row_is_blank(values: list[Any]) -> bool:
    return all(value is None or str(value).strip() == "" for value in values)


def _row_text(values: list[Any], price_columns: set[int]) -> str:
    parts: list[str] = []
    for index, value in enumerate(values):
        if index in price_columns or value is None:
            continue
        text = str(value).strip()
        if text:
            parts.append(text)
    return " | ".join(parts)
