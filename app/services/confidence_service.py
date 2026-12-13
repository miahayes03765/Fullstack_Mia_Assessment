"""Apply matching confidence and mandatory review rules without treating scores as certainty."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional, Sequence

from app.schemas.rfq import RFQLine
from app.services.validation_service import ValidationResult, validate_lines

DEFAULT_CONFIDENCE_THRESHOLD = 0.80

MANDATORY_REVIEW_FLAGS = frozenset(
    {
        "missing_quantity",
        "ambiguous_quantity",
        "invalid_quantity",
        "not_carried",
        "unresolved_product",
        "ambiguous_match",
        "discontinued_replaced",
        "discontinued",
        "stub",
        "unavailable",
        "invalid_part_number",
        "needs_human_review",
        "conflicting_specification",
        "missing_critical_attribute",
        "unparsed",
        "contextual_reference",
        "invalid_unit",
        "invalid_match_method",
        "invalid_confidence",
        "validation_failed",
    }
)


@dataclass
class ConfidenceDecision:
    """Review decision for one line. Confidence is never a correctness guarantee."""

    line: RFQLine
    confidence: Optional[float]
    threshold: float
    below_threshold: bool
    mandatory_review: bool
    needs_review: bool
    review_reasons: list[str] = field(default_factory=list)
    guaranteed_correct: bool = False
    flags: list[str] = field(default_factory=list)


@dataclass
class ConfidenceResult:
    """Confidence handling output. Lines stay in their original order."""

    lines: list[RFQLine] = field(default_factory=list)
    decisions: list[ConfidenceDecision] = field(default_factory=list)
    threshold: float = DEFAULT_CONFIDENCE_THRESHOLD


def configured_threshold(threshold: Optional[float] = None) -> float:
    """Return the caller threshold, the environment override, or 0.80."""
    if threshold is None:
        raw = os.getenv("CONFIDENCE_THRESHOLD", "")
        if raw.strip():
            try:
                threshold = float(raw)
            except ValueError:
                threshold = DEFAULT_CONFIDENCE_THRESHOLD
        else:
            threshold = DEFAULT_CONFIDENCE_THRESHOLD
    if threshold < 0 or threshold > 1:
        raise ValueError("confidence threshold must be between 0 and 1")
    return threshold


def apply_confidence(
    lines: Sequence[RFQLine],
    threshold: Optional[float] = None,
) -> ConfidenceResult:
    """Keep matching confidence and apply review rules to every line."""
    limit = configured_threshold(threshold)
    result = ConfidenceResult(threshold=limit)
    for line in lines:
        decision = decide_review(line, limit)
        result.decisions.append(decision)
        result.lines.append(decision.line)
    return result


def validate_and_apply_confidence(
    lines: Sequence[object],
    descriptions: Optional[Sequence[Optional[str]]] = None,
    threshold: Optional[float] = None,
) -> tuple[ValidationResult, ConfidenceResult]:
    """Validate lines, then apply confidence handling without dropping any line."""
    validated = validate_lines(lines, descriptions)
    handled = apply_confidence(validated.lines, threshold)
    return validated, handled


def decide_review(line: RFQLine, threshold: Optional[float] = None) -> ConfidenceDecision:
    """Decide whether one line needs review. Mandatory conditions override confidence."""
    limit = configured_threshold(threshold)
    flags = list(line.flags)
    reasons = _review_reasons(line)
    mandatory = bool(reasons)
    confidence = line.confidence
    below = confidence is not None and confidence < limit

    if confidence is None and line.ridgeline_part_number is not None:
        reasons.append("Matched line has no confidence score.")
        mandatory = True
    if below:
        reasons.append(f"Confidence {confidence} is below the {limit:.2f} review threshold.")
        _add_flag(flags, "low_confidence")
    if line.ridgeline_part_number is None and "stub" not in flags and "not_carried" not in flags:
        if "Unknown product requires review." not in reasons:
            reasons.append("Unknown product requires review.")
        mandatory = True
        _add_flag(flags, "needs_human_review")

    needs_review = mandatory or below or bool(flags) or line.needs_review
    if needs_review:
        _add_flag(flags, "needs_human_review")

    note = line.note
    if needs_review and reasons:
        explanation = " ".join(reasons)
        if note and explanation not in note:
            note = f"{note} {explanation}"
        elif not note:
            note = explanation

    updated = line.model_copy(
        update={
            "confidence": confidence,
            "needs_review": needs_review,
            "flags": flags,
            "note": note,
            "as_written": line.as_written,
        }
    )
    return ConfidenceDecision(
        line=updated,
        confidence=confidence,
        threshold=limit,
        below_threshold=below,
        mandatory_review=mandatory,
        needs_review=needs_review,
        review_reasons=reasons,
        guaranteed_correct=False,
        flags=flags,
    )


def _review_reasons(line: RFQLine) -> list[str]:
    flags = set(line.flags)
    note = (line.note or "").lower()
    text = line.as_written.lower()
    reasons: list[str] = []

    if flags & {"missing_critical_attribute"} or (
        line.ridgeline_part_number is None and "missing" in note and "attribute" in note
    ):
        reasons.append("Missing critical product attributes require review.")
    if flags & {"not_carried", "unresolved_product"} or (
        line.ridgeline_part_number is None and "does not exist" in note
    ):
        reasons.append("Unknown product requires review.")
    if flags & {"conflicting_specification"} or "conflict" in note:
        reasons.append("Conflicting specifications require review.")
    if "ambiguous_quantity" in flags or "not a reliable number" in note or _ambiguous_quantity_text(text):
        reasons.append("Ambiguous quantity requires review.")
    elif "missing_quantity" in flags or (line.quantity is None and "stub" not in flags):
        reasons.append("Missing quantity requires review.")
    if line.quantity is not None and line.quantity <= 0:
        reasons.append("Quantity must be positive when present.")
    if flags & {"discontinued_replaced", "discontinued"}:
        reasons.append("Discontinued substitution requires review.")
    if "stub" in flags:
        reasons.append("Stubbed document processing requires review.")
    if "ambiguous_match" in flags:
        reasons.append("Ambiguous match requires review.")
    if "unavailable" in flags:
        reasons.append("Unavailable product requires review.")
    if flags & {"invalid_quantity", "invalid_unit", "invalid_match_method", "invalid_confidence", "invalid_part_number"}:
        reasons.append("Validation failure requires review.")
    if "contextual_reference" in flags and ("last order" in text or "the usual" in text or line.ridgeline_part_number is None):
        reasons.append("Contextual reference requires review.")
    if "unparsed" in flags:
        reasons.append("Unparsed line requires review.")
    if flags & MANDATORY_REVIEW_FLAGS and not reasons:
        reasons.append("Mandatory review flag requires human review.")
    return reasons


def _ambiguous_quantity_text(text: str) -> bool:
    return any(token in text for token in ("a few", "several", "some ", "various", "assorted"))


def _add_flag(flags: list[str], flag: str) -> None:
    if flag not in flags:
        flags.append(flag)
