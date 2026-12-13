"""Intentional image parser stub. OCR is not performed."""

from __future__ import annotations

from typing import Optional

from app.parsers.common import (
    MAX_IMAGE_BYTES,
    ParsedDocument,
    PathLike,
    error_document,
    read_bytes,
    validate_input_file,
)

SOURCE_FORMAT = "image"
ALLOWED_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff")

PREVIEW_MESSAGE = (
    "Unsupported image preview required: handwritten or image RFQs need manual preview. "
    "OCR has not been performed."
)


def parse_image(path: PathLike) -> ParsedDocument:
    """Validate an image RFQ and return an unsupported preview-required result."""
    validated, failure = validate_input_file(path, SOURCE_FORMAT, ALLOWED_SUFFIXES, MAX_IMAGE_BYTES)
    if failure is not None or validated is None:
        return failure or error_document(path, SOURCE_FORMAT, "image validation failed")

    raw, read_failure = read_bytes(validated, SOURCE_FORMAT)
    if read_failure is not None or raw is None:
        return read_failure or error_document(validated, SOURCE_FORMAT, "image could not be read")

    kind = _image_kind(raw)
    if kind is None:
        return error_document(validated, SOURCE_FORMAT, "image file is malformed: unrecognized image content")
    if not _extension_matches(validated.suffix.lower(), kind):
        return error_document(
            validated,
            SOURCE_FORMAT,
            f"image file is malformed: content is {kind}, which does not match {validated.suffix.lower()}",
        )

    width, height = _png_dimensions(raw) if kind == "png" else (None, None)
    metadata = {
        "filename": validated.name,
        "image_type": kind,
        "width": width,
        "height": height,
        "preview_required": True,
    }
    return ParsedDocument(
        source_path=str(validated),
        source_format=SOURCE_FORMAT,
        status="unsupported",
        text="",
        warnings=[PREVIEW_MESSAGE],
        needs_preview=True,
        ocr_performed=False,
        metadata=metadata,
        context=[PREVIEW_MESSAGE],
    )


def _image_kind(raw: bytes) -> Optional[str]:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if raw.startswith(b"GIF87a") or raw.startswith(b"GIF89a"):
        return "gif"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "webp"
    if raw.startswith(b"II*\x00") or raw.startswith(b"MM\x00*"):
        return "tiff"
    return None


def _extension_matches(suffix: str, kind: str) -> bool:
    expected = {
        ".png": {"png"},
        ".jpg": {"jpeg"},
        ".jpeg": {"jpeg"},
        ".gif": {"gif"},
        ".webp": {"webp"},
        ".tif": {"tiff"},
        ".tiff": {"tiff"},
    }
    return kind in expected.get(suffix, set())


def _png_dimensions(raw: bytes) -> tuple[Optional[int], Optional[int]]:
    if len(raw) < 24:
        return None, None
    width = int.from_bytes(raw[16:20], "big")
    height = int.from_bytes(raw[20:24], "big")
    return width, height
