"""RFQ parsers for text, PDF, spreadsheet, and image inputs."""

from __future__ import annotations

from pathlib import Path

from app.parsers.common import ParsedDocument, error_document, forbidden_reason
from app.parsers.email_parser import parse_email
from app.parsers.excel_parser import parse_excel
from app.parsers.image_parser import parse_image
from app.parsers.pdf_parser import parse_pdf

__all__ = [
    "ParsedDocument",
    "parse_document",
    "parse_email",
    "parse_excel",
    "parse_image",
    "parse_pdf",
]


def parse_document(path: str | Path) -> ParsedDocument:
    """Dispatch a source file to the parser for its extension."""
    blocked = forbidden_reason(path)
    if blocked:
        return error_document(path, "unknown", blocked)
    suffix = Path(path).suffix.lower()
    if suffix in {".txt", ".eml"}:
        return parse_email(path)
    if suffix == ".pdf":
        return parse_pdf(path)
    if suffix in {".xlsx", ".xlsm"}:
        return parse_excel(path)
    if suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff"}:
        return parse_image(path)
    return error_document(path, "unknown", f"unsupported file type '{suffix or '(none)'}'")
