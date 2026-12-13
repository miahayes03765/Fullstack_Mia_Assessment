"""Shared validation and result types for format-specific RFQ parsers."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

PathLike = Union[str, Path]

MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_EXCEL_BYTES = 10 * 1024 * 1024
MAX_IMAGE_BYTES = 15 * 1024 * 1024

FORBIDDEN_DIR_NAMES = frozenset({"answer_key"})
FORBIDDEN_FILE_NAMES = frozenset({"products.csv"})


@dataclass
class ParsedDocument:
    """Format-neutral parser result. Product matching is out of scope."""

    source_path: str
    source_format: str
    status: str
    text: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    context: list[str] = field(default_factory=list)
    later_instructions: list[str] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    pages: list[dict[str, Any]] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    non_item_rows: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    needs_preview: bool = False
    ocr_performed: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def error_document(
    path: PathLike,
    source_format: str,
    message: str,
    *,
    errors: Optional[list[str]] = None,
) -> ParsedDocument:
    """Build a failed parse result without raising to the caller."""
    return ParsedDocument(
        source_path=str(path),
        source_format=source_format,
        status="error",
        errors=errors or [message],
    )


def forbidden_reason(path: PathLike) -> Optional[str]:
    return _forbidden_reason(Path(path))


def _forbidden_reason(path: Path) -> Optional[str]:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    parts = {part.lower() for part in resolved.parts}
    if parts & FORBIDDEN_DIR_NAMES:
        return "answer key files are not readable by parsers"
    if resolved.name.lower() in FORBIDDEN_FILE_NAMES:
        return "product pricing files are not readable by parsers"
    return None


def validate_input_file(
    path: PathLike,
    source_format: str,
    allowed_suffixes: tuple[str, ...],
    max_bytes: int,
) -> tuple[Optional[Path], Optional[ParsedDocument]]:
    """Validate existence, type, and size before a parser reads the file."""
    candidate = Path(path)
    forbidden = _forbidden_reason(candidate)
    if forbidden:
        return None, error_document(candidate, source_format, forbidden)

    if not candidate.exists():
        return None, error_document(candidate, source_format, f"file does not exist: {candidate}")
    if not candidate.is_file():
        return None, error_document(candidate, source_format, f"path is not a file: {candidate}")

    suffix = candidate.suffix.lower()
    if suffix not in allowed_suffixes:
        allowed = ", ".join(allowed_suffixes)
        return None, error_document(
            candidate,
            source_format,
            f"unsupported file type '{suffix or '(none)'}'; expected one of: {allowed}",
        )

    try:
        size = candidate.stat().st_size
    except OSError as exc:
        return None, error_document(candidate, source_format, f"could not read file size: {exc}")

    if size <= 0:
        return None, error_document(candidate, source_format, f"file is empty: {candidate}")
    if size > max_bytes:
        return None, error_document(
            candidate,
            source_format,
            f"file is too large: {size} bytes exceeds the {max_bytes} byte limit",
        )
    return candidate, None


def read_bytes(path: Path, source_format: str) -> tuple[Optional[bytes], Optional[ParsedDocument]]:
    """Read a validated file and convert I/O failures into a parse error."""
    try:
        return path.read_bytes(), None
    except OSError as exc:
        return None, error_document(path, source_format, f"could not read file: {exc}")
