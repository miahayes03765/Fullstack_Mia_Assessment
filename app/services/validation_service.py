"""Validate extracted and matched RFQ lines without dropping invalid items."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from pydantic import ValidationError

from app.schemas.rfq import MatchMethod, RFQLine

ALLOWED_UNITS = frozenset({"EA", "BX", "CS", "PR", "PK", "FT", "RL", "PAIL"})
UNIT_ALIASES = {
    "EACH": "EA",
    "Eaches": "EA",
    "BOX": "BX",
    "BOXES": "BX",
    "CASE": "CS",
    "CASES": "CS",
    "PAIR": "PR",
    "PAIRS": "PR",
    "PACK": "PK",
    "PACKS": "PK",
    "PAILS": "PAIL",
    "FOOT": "FT",
    "FEET": "FT",
    "ROLL": "RL",
    "ROLLS": "RL",
}
ALLOWED_MATCH_METHODS = frozenset(method.value for method in MatchMethod)
UNKNOWN_MARKERS = frozenset(
    {"", "unknown", "n/a", "na", "none", "null", "nil", "-", "?", "undefined", "unspecified"}
)
PART_NUMBER_RE = re.compile(r"^RL\d+$")
LineInput = Union[RFQLine, Mapping[str, Any]]


@dataclass(frozen=True)
class ValidationIssue:
    """One structured validation failure for a retained line."""

    line: int
    field: str
    code: str
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "line": self.line,
            "field": self.field,
            "code": self.code,
            "message": self.message,
        }


@dataclass
class ValidatedLine:
    """One line after validation. The original description is unchanged."""

    line: RFQLine
    errors: list[ValidationIssue] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    description: Optional[str] = None
    valid: bool = True


@dataclass
class ValidationResult:
    """Validation output for a set of lines. Invalid lines stay in place."""

    lines: list[RFQLine] = field(default_factory=list)
    records: list[ValidatedLine] = field(default_factory=list)
    errors: list[ValidationIssue] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    descriptions: list[Optional[str]] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.errors


def validate_lines(
    lines: Sequence[LineInput],
    descriptions: Optional[Sequence[Optional[str]]] = None,
) -> ValidationResult:
    """Validate every extracted line and keep the original order."""
    result = ValidationResult()
    for index, item in enumerate(lines):
        description = None
        if descriptions is not None and index < len(descriptions):
            description = descriptions[index]
        record = validate_line(item, description=description, fallback_line=index + 1)
        result.records.append(record)
        result.lines.append(record.line)
        result.errors.extend(record.errors)
        result.descriptions.append(record.description)
        for flag in record.flags:
            if flag not in result.flags:
                result.flags.append(flag)
    return result


def validate_line(
    item: LineInput,
    description: Optional[str] = None,
    fallback_line: int = 1,
) -> ValidatedLine:
    """Validate one line. Unknown values become null and the line is kept."""
    source = _as_mapping(item)
    errors: list[ValidationIssue] = []
    flags = _existing_flags(source.get("flags"))
    line_number = _line_number(source.get("line"), fallback_line, errors, flags)

    original_text = source.get("as_written")
    as_written = original_text if isinstance(original_text, str) else ""
    if not as_written.strip():
        as_written = "unparsed line"
        errors.append(
            ValidationIssue(line_number, "as_written", "missing_description", "Original line text is missing and was kept for review.")
        )
        _add_flag(flags, "needs_human_review")
        _add_flag(flags, "unparsed")
    # Keep the caller's original description exactly, including blank text.
    preserved_description = description

    quantity = _normalize_quantity(source.get("quantity"), line_number, errors, flags)
    unit = _normalize_unit(source.get("unit"), line_number, errors, flags)
    part_number = _normalize_part(source.get("ridgeline_part_number"), line_number, errors, flags)
    match_method = _normalize_method(source.get("match_method"), line_number, errors, flags)
    confidence = _normalize_confidence(source.get("confidence"), line_number, errors, flags)
    note = _normalize_note(source.get("note", source.get("notes")))

    if part_number is None:
        match_method = None if match_method is None or "invalid_match_method" in flags else match_method
        if match_method is not None and part_number is None:
            match_method = None
    if part_number is None and source.get("match_method") not in (None, "") and not _is_unknown(source.get("match_method")):
        if match_method is not None:
            match_method = None

    if quantity is not None and quantity <= 0:
        errors.append(
            ValidationIssue(line_number, "quantity", "quantity_not_positive", "Quantity must be positive when present.")
        )
        _add_flag(flags, "invalid_quantity")
        _add_flag(flags, "needs_human_review")

    if quantity is None and "missing_quantity" not in flags and source.get("quantity") is None:
        pass

    needs_review = bool(source.get("needs_review")) or bool(flags) or bool(errors)
    if "stub" in flags and not (note and str(note).strip()):
        note = "Stubbed document processing requires manual review."
        errors.append(
            ValidationIssue(line_number, "note", "stub_note_required", "A stub line needs the reason in note.")
        )

    try:
        validated = RFQLine(
            line=line_number,
            as_written=as_written,
            quantity=quantity if quantity is None or quantity >= 0 else None,
            unit=unit,
            ridgeline_part_number=part_number,
            match_method=match_method,
            confidence=confidence,
            needs_review=needs_review,
            flags=flags,
            note=note,
        )
    except ValidationError as exc:
        errors.append(
            ValidationIssue(
                line_number,
                "line",
                "schema_validation_failed",
                str(exc.errors()[0]["msg"]) if exc.errors() else "Line failed schema validation.",
            )
        )
        _add_flag(flags, "needs_human_review")
        _add_flag(flags, "validation_failed")
        validated = RFQLine(
            line=max(line_number, 1),
            as_written=as_written.strip() or "unparsed line",
            quantity=quantity if isinstance(quantity, float) and quantity >= 0 else None,
            unit=unit if isinstance(unit, str) else None,
            ridgeline_part_number=None,
            match_method=None,
            confidence=None,
            needs_review=True,
            flags=flags,
            note=note or "Line failed validation and was kept for review.",
        )

    if isinstance(original_text, str) and original_text.strip() and validated.as_written != original_text.strip():
        # RFQLine strips surrounding whitespace. Restore the original description text.
        validated = validated.model_copy(update={"as_written": original_text})

    return ValidatedLine(
        line=validated,
        errors=errors,
        flags=list(validated.flags),
        description=preserved_description,
        valid=not errors,
    )


def _as_mapping(item: LineInput) -> dict[str, Any]:
    if isinstance(item, RFQLine):
        return item.model_dump()
    if isinstance(item, Mapping):
        return dict(item)
    return {"line": 1, "as_written": "", "flags": ["unparsed"], "note": "Line input was not a recognized record."}


def _line_number(value: Any, fallback: int, errors: list[ValidationIssue], flags: list[str]) -> int:
    if isinstance(value, bool) or value is None:
        return max(fallback, 1)
    try:
        number = int(value)
    except (TypeError, ValueError):
        errors.append(ValidationIssue(max(fallback, 1), "line", "invalid_line_number", "Line number must be a positive integer."))
        _add_flag(flags, "needs_human_review")
        return max(fallback, 1)
    if number < 1:
        errors.append(ValidationIssue(max(fallback, 1), "line", "invalid_line_number", "Line number must be a positive integer."))
        _add_flag(flags, "needs_human_review")
        return max(fallback, 1)
    return number


def _existing_flags(value: Any) -> list[str]:
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes)):
        return []
    flags: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            _add_flag(flags, item.strip())
    return flags


def _add_flag(flags: list[str], flag: str) -> None:
    if flag not in flags:
        flags.append(flag)


def _is_unknown(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value.strip().lower() in UNKNOWN_MARKERS:
        return True
    return False


def _normalize_quantity(
    value: Any,
    line_number: int,
    errors: list[ValidationIssue],
    flags: list[str],
) -> Optional[float]:
    if _is_unknown(value):
        if isinstance(value, str) and value.strip():
            _add_flag(flags, "missing_quantity")
        return None
    if isinstance(value, bool):
        errors.append(ValidationIssue(line_number, "quantity", "invalid_quantity", "Quantity must be a number or null."))
        _add_flag(flags, "invalid_quantity")
        _add_flag(flags, "needs_human_review")
        return None
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
            value = float(text)
        else:
            errors.append(ValidationIssue(line_number, "quantity", "ambiguous_quantity", "Quantity is ambiguous and was left null."))
            _add_flag(flags, "ambiguous_quantity")
            _add_flag(flags, "needs_human_review")
            return None
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            errors.append(ValidationIssue(line_number, "quantity", "invalid_quantity", "Quantity must be a finite number."))
            _add_flag(flags, "invalid_quantity")
            _add_flag(flags, "needs_human_review")
            return None
        return number
    errors.append(ValidationIssue(line_number, "quantity", "invalid_quantity", "Quantity must be a number or null."))
    _add_flag(flags, "invalid_quantity")
    _add_flag(flags, "needs_human_review")
    return None


def _normalize_unit(
    value: Any,
    line_number: int,
    errors: list[ValidationIssue],
    flags: list[str],
) -> Optional[str]:
    if _is_unknown(value):
        return None
    if not isinstance(value, str):
        errors.append(ValidationIssue(line_number, "unit", "invalid_unit", "Unit must be a string or null."))
        _add_flag(flags, "invalid_unit")
        _add_flag(flags, "needs_human_review")
        return None
    cleaned = value.strip().upper()
    alias = UNIT_ALIASES.get(cleaned) or UNIT_ALIASES.get(value.strip())
    candidate = alias or cleaned
    if candidate not in ALLOWED_UNITS:
        errors.append(
            ValidationIssue(
                line_number,
                "unit",
                "invalid_unit",
                f"Unit {value!r} is not an allowed unit.",
            )
        )
        _add_flag(flags, "invalid_unit")
        _add_flag(flags, "needs_human_review")
        return cleaned
    return candidate


def _normalize_part(
    value: Any,
    line_number: int,
    errors: list[ValidationIssue],
    flags: list[str],
) -> Optional[str]:
    if _is_unknown(value):
        return None
    if not isinstance(value, str):
        errors.append(
            ValidationIssue(line_number, "ridgeline_part_number", "invalid_part_number", "Part number must be a string or null.")
        )
        _add_flag(flags, "invalid_part_number")
        _add_flag(flags, "needs_human_review")
        return None
    cleaned = value.strip().upper()
    if not PART_NUMBER_RE.fullmatch(cleaned):
        errors.append(
            ValidationIssue(
                line_number,
                "ridgeline_part_number",
                "invalid_part_number",
                f"{value!r} is not a valid Ridgeline part number.",
            )
        )
        _add_flag(flags, "invalid_part_number")
        _add_flag(flags, "needs_human_review")
        return None
    return cleaned


def _normalize_method(
    value: Any,
    line_number: int,
    errors: list[ValidationIssue],
    flags: list[str],
) -> Optional[str]:
    if _is_unknown(value):
        return None
    if not isinstance(value, str):
        errors.append(
            ValidationIssue(line_number, "match_method", "invalid_match_method", "Match method must be a string or null.")
        )
        _add_flag(flags, "invalid_match_method")
        _add_flag(flags, "needs_human_review")
        return None
    cleaned = value.strip().lower()
    if cleaned not in ALLOWED_MATCH_METHODS:
        errors.append(
            ValidationIssue(
                line_number,
                "match_method",
                "invalid_match_method",
                f"Match method {value!r} is not allowed.",
            )
        )
        _add_flag(flags, "invalid_match_method")
        _add_flag(flags, "needs_human_review")
        return None
    return cleaned


def _normalize_confidence(
    value: Any,
    line_number: int,
    errors: list[ValidationIssue],
    flags: list[str],
) -> Optional[float]:
    if _is_unknown(value):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        if isinstance(value, str):
            try:
                value = float(value.strip())
            except ValueError:
                errors.append(
                    ValidationIssue(line_number, "confidence", "invalid_confidence", "Confidence must be a number between 0 and 1 or null.")
                )
                _add_flag(flags, "invalid_confidence")
                _add_flag(flags, "needs_human_review")
                return None
        else:
            errors.append(
                ValidationIssue(line_number, "confidence", "invalid_confidence", "Confidence must be a number between 0 and 1 or null.")
            )
            _add_flag(flags, "invalid_confidence")
            _add_flag(flags, "needs_human_review")
            return None
    number = float(value)
    if not math.isfinite(number) or number < 0 or number > 1:
        errors.append(
            ValidationIssue(line_number, "confidence", "invalid_confidence", "Confidence must be between 0 and 1 when present.")
        )
        _add_flag(flags, "invalid_confidence")
        _add_flag(flags, "needs_human_review")
        return None
    return number


def _normalize_note(value: Any) -> Optional[str]:
    if _is_unknown(value):
        return None
    if not isinstance(value, str):
        return None
    return value if value.strip() else None
