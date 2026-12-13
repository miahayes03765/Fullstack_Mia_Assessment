"""Review-decision tests for confidence threshold and mandatory human review."""

from __future__ import annotations

from app.schemas.rfq import RFQLine
from app.services.confidence_service import apply_confidence, decide_review, validate_and_apply_confidence


def _line(**overrides) -> RFQLine:
    payload = {
        "line": 1,
        "as_written": "20 ea 6204-2RS bearings",
        "quantity": 20,
        "unit": "EA",
        "ridgeline_part_number": "RL171482",
        "match_method": "description",
        "confidence": 0.90,
        "needs_review": False,
        "flags": [],
        "note": None,
    }
    payload.update(overrides)
    return RFQLine(**payload)


def test_matching_confidence_is_preserved_above_threshold() -> None:
    decision = decide_review(_line(confidence=0.90))

    assert decision.confidence == 0.90
    assert decision.line.confidence == 0.90
    assert decision.threshold == 0.80
    assert decision.needs_review is False
    assert decision.guaranteed_correct is False
    assert decision.mandatory_review is False


def test_confidence_below_threshold_requires_review() -> None:
    decision = decide_review(_line(confidence=0.79))

    assert decision.line.confidence == 0.79
    assert decision.below_threshold is True
    assert decision.needs_review is True
    assert "low_confidence" in decision.flags
    assert decision.guaranteed_correct is False


def test_configurable_threshold_changes_review_decision() -> None:
    decision = decide_review(_line(confidence=0.85), threshold=0.90)

    assert decision.threshold == 0.90
    assert decision.below_threshold is True
    assert decision.needs_review is True
    assert decision.line.confidence == 0.85


def test_high_confidence_does_not_clear_mandatory_review() -> None:
    decision = decide_review(
        _line(
            confidence=0.99,
            flags=["discontinued_replaced"],
            note="RL150432 is discontinued and replaced by RL120374.",
            ridgeline_part_number="RL120374",
            match_method="cross_reference",
        )
    )

    assert decision.line.confidence == 0.99
    assert decision.mandatory_review is True
    assert decision.needs_review is True
    assert decision.guaranteed_correct is False
    assert any("Discontinued" in reason for reason in decision.review_reasons)


def test_missing_quantity_requires_review() -> None:
    decision = decide_review(
        _line(
            as_written="o-rings 214 buna",
            quantity=None,
            flags=["missing_quantity"],
            note="Quantity could not be reliably identified.",
        )
    )

    assert decision.needs_review is True
    assert any("quantity" in reason.lower() for reason in decision.review_reasons)


def test_ambiguous_quantity_requires_review() -> None:
    decision = decide_review(
        _line(
            as_written="nitrile gloves L - a few boxes",
            quantity=None,
            unit="BX",
            flags=["missing_quantity", "ambiguous_quantity"],
            note="Quantity is not a reliable number and was left empty.",
            ridgeline_part_number="RL153354",
        )
    )

    assert decision.needs_review is True
    assert any("Ambiguous quantity" in reason for reason in decision.review_reasons)


def test_unknown_product_requires_review() -> None:
    decision = decide_review(
        _line(
            as_written="NF-999120 Chlorine residual test kit",
            ridgeline_part_number=None,
            match_method=None,
            confidence=None,
            flags=["not_carried"],
            note="No catalog product matches the requested description and attributes.",
        )
    )

    assert decision.needs_review is True
    assert decision.line.ridgeline_part_number is None
    assert any("Unknown product" in reason for reason in decision.review_reasons)


def test_missing_critical_attributes_require_review() -> None:
    decision = decide_review(
        _line(
            as_written="6204 bearings",
            ridgeline_part_number=None,
            match_method=None,
            confidence=None,
            flags=["ambiguous_match", "missing_critical_attribute"],
            note="Multiple catalog products remain after attribute comparison.",
        )
    )

    assert decision.needs_review is True
    assert any("critical product attributes" in reason for reason in decision.review_reasons)


def test_conflicting_specifications_require_review() -> None:
    decision = decide_review(
        _line(
            confidence=0.95,
            flags=["conflicting_specification"],
            note="Requested seal conflicts with the catalog specification.",
        )
    )

    assert decision.needs_review is True
    assert any("Conflicting specifications" in reason for reason in decision.review_reasons)


def test_stubbed_document_requires_review() -> None:
    decision = decide_review(
        _line(
            as_written="handwritten image RFQ",
            quantity=None,
            unit=None,
            ridgeline_part_number=None,
            match_method=None,
            confidence=None,
            flags=["stub"],
            note="Handwritten image requires manual preview. OCR was not performed.",
            needs_review=True,
        )
    )

    assert decision.needs_review is True
    assert any("Stubbed document" in reason for reason in decision.review_reasons)
    assert decision.line.as_written == "handwritten image RFQ"


def test_confidence_is_never_treated_as_guaranteed_correctness() -> None:
    result = apply_confidence([_line(confidence=1.0, match_method="ridgeline_part_number", ridgeline_part_number="RL159429")])

    assert result.decisions[0].guaranteed_correct is False
    assert result.lines[0].confidence == 1.0


def test_validation_failures_still_receive_review_decisions() -> None:
    validated, handled = validate_and_apply_confidence(
        [
            {
                "line": 1,
                "as_written": "20 ea 6204-2RS bearings",
                "quantity": -2,
                "unit": "EA",
                "ridgeline_part_number": "RL171482",
                "match_method": "description",
                "confidence": 0.95,
                "flags": [],
            },
            {
                "line": 2,
                "as_written": "handwritten image RFQ",
                "quantity": None,
                "unit": None,
                "flags": ["stub"],
                "note": "Handwritten image requires manual preview.",
            },
        ]
    )

    assert len(handled.lines) == 2
    assert validated.errors
    assert handled.lines[0].needs_review is True
    assert handled.lines[0].as_written == "20 ea 6204-2RS bearings"
    assert handled.lines[1].needs_review is True
    assert handled.decisions[0].guaranteed_correct is False
