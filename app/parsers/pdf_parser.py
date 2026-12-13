"""PDF RFQ parser that extracts text page by page with pypdf."""

from __future__ import annotations

import re
from typing import Any, Optional

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.parsers.common import (
    MAX_PDF_BYTES,
    ParsedDocument,
    PathLike,
    error_document,
    validate_input_file,
)

SOURCE_FORMAT = "pdf"
ALLOWED_SUFFIXES = (".pdf",)

INSTRUCTION_RE = re.compile(
    r"(please note|substitut|equivalent|ship to|deliver|terms|reply by|buyer:|change|instead)",
    re.IGNORECASE,
)


def parse_pdf(path: PathLike) -> ParsedDocument:
    """Extract PDF text page by page and keep document context for later steps."""
    validated, failure = validate_input_file(path, SOURCE_FORMAT, ALLOWED_SUFFIXES, MAX_PDF_BYTES)
    if failure is not None or validated is None:
        return failure or error_document(path, SOURCE_FORMAT, "PDF validation failed")

    try:
        header = validated.read_bytes()[:5]
    except OSError as exc:
        return error_document(validated, SOURCE_FORMAT, f"could not read file: {exc}")
    if not header.startswith(b"%PDF"):
        return error_document(validated, SOURCE_FORMAT, "PDF file is malformed: missing %PDF header")

    try:
        reader = PdfReader(str(validated))
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception as exc:
                return error_document(validated, SOURCE_FORMAT, f"PDF is encrypted and could not be read: {exc}")
            if unlocked == 0:
                return error_document(validated, SOURCE_FORMAT, "PDF is encrypted and could not be read")
        page_count = len(reader.pages)
    except PdfReadError as exc:
        return error_document(validated, SOURCE_FORMAT, f"PDF extraction failed: {exc}")
    except Exception as exc:
        return error_document(validated, SOURCE_FORMAT, f"PDF extraction failed: {exc}")

    if page_count == 0:
        return error_document(validated, SOURCE_FORMAT, "PDF extraction failed: document has no pages")

    pages: list[dict[str, Any]] = []
    warnings: list[str] = []
    errors: list[str] = []
    text_parts: list[str] = []

    for index, page in enumerate(reader.pages, start=1):
        page_result = _extract_page(page, index)
        pages.append(page_result)
        if page_result.get("error"):
            errors.append(str(page_result["error"]))
        warnings.extend(page_result.get("warnings") or [])
        page_text = str(page_result.get("text") or "")
        text_parts.append(f"--- page {index} ---\n{page_text}".rstrip())

    full_text = "\n\n".join(text_parts).strip()
    extracted_any = any(str(page.get("text") or "").strip() for page in pages)
    if errors and not extracted_any:
        return ParsedDocument(
            source_path=str(validated),
            source_format=SOURCE_FORMAT,
            status="error",
            pages=pages,
            errors=errors,
            warnings=warnings,
            metadata={"page_count": page_count, "filename": validated.name},
        )

    context, later_instructions = _pdf_context(pages)
    headers = _pdf_headers(reader, pages)
    status = "ok" if extracted_any or not errors else "error"
    if not extracted_any:
        warnings.append("PDF text extraction returned no text; OCR was not performed")

    return ParsedDocument(
        source_path=str(validated),
        source_format=SOURCE_FORMAT,
        status=status,
        text=full_text,
        headers=headers,
        context=context,
        later_instructions=later_instructions,
        pages=pages,
        errors=errors,
        warnings=warnings,
        needs_preview=not extracted_any,
        ocr_performed=False,
        metadata={"page_count": page_count, "filename": validated.name},
    )


def _extract_page(page: Any, index: int) -> dict[str, Any]:
    warnings: list[str] = []
    try:
        plain = page.extract_text() or ""
    except Exception as exc:
        return {
            "page": index,
            "text": "",
            "empty": True,
            "scanned": _page_has_images(page),
            "error": f"page {index}: extraction failed: {exc}",
            "warnings": [f"page {index}: extraction failed: {exc}"],
        }

    layout = ""
    try:
        layout = page.extract_text(extraction_mode="layout") or ""
    except Exception:
        layout = ""

    text = layout if len(layout.strip()) >= len(plain.strip()) else plain
    if plain.strip() and plain.strip() not in text:
        missing = [line for line in plain.splitlines() if line.strip() and line.strip() not in text]
        if missing:
            text = text.rstrip() + "\n" + "\n".join(missing)

    empty = not text.strip()
    scanned = empty and _page_has_images(page)
    if scanned:
        warnings.append(
            f"page {index} appears scanned or image-only; text extraction returned no text and OCR was not performed"
        )
    elif empty:
        warnings.append(f"page {index} is empty")

    return {
        "page": index,
        "text": text,
        "empty": empty,
        "scanned": scanned,
        "error": None,
        "warnings": warnings,
    }


def _page_has_images(page: Any) -> bool:
    try:
        resources = page.get("/Resources")
        if resources is None:
            return False
        resources = resources.get_object()
        xobjects = resources.get("/XObject")
        if xobjects is None:
            return False
        xobjects = xobjects.get_object()
        for name in xobjects:
            obj = xobjects[name].get_object()
            if str(obj.get("/Subtype")) == "/Image":
                return True
    except Exception:
        return False
    return False


def _pdf_headers(reader: PdfReader, pages: list[dict[str, Any]]) -> dict[str, str]:
    headers: dict[str, str] = {}
    metadata = reader.metadata
    if metadata is not None:
        title = getattr(metadata, "title", None)
        if title:
            headers["Title"] = str(title)
    first_text = ""
    for page in pages:
        if str(page.get("text") or "").strip():
            first_text = str(page.get("text") or "")
            break
    for line in first_text.splitlines():
        stripped = line.strip()
        if stripped:
            headers.setdefault("DocumentHeader", stripped)
            break
    rfq_match = re.search(r"RFQ\s*#:?\s*([A-Z0-9-]+)", first_text, re.IGNORECASE)
    if rfq_match:
        headers["RFQ"] = rfq_match.group(1)
    return headers


def _pdf_context(pages: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    context: list[str] = []
    later_instructions: list[str] = []
    for page in pages:
        page_number = page.get("page")
        for line in str(page.get("text") or "").splitlines():
            stripped = " ".join(line.split())
            if not stripped:
                continue
            if INSTRUCTION_RE.search(stripped):
                context.append(f"page {page_number}: {stripped}")
                later_instructions.append(stripped)
    return context, later_instructions
