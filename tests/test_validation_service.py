"""Validation failure tests for quantities, units, methods, confidence, and unknown values."""

from __future__ import annotations

from app.schemas.rfq import RFQLine
from app.services.validation_service import validate_line, validate_lines


def _record(**overrides):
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
    return payload


def test_valid_line_preserves_original_description() -> None:
    original = "20 ea 6204-2RS bearings"
    result = validate_lines([_record(as_written=original)], descriptions=["Deep groove request"])

    assert len(result.lines) == 1
    assert result.lines[0].as_written == original
    assert result.descriptions == ["Deep groove request"]
    assert result.valid is True
    assert result.lines[0].quantity == 20
    assert result.lines[0].unit == "EA"


def test_non_positive_quantity_is_a_validation_failure() -> None:
    zero = validate_line(_record(quantity=0))
    negative = validate_line(_record(line=2, quantity=-4, as_written="RL159429 x -4"))

    assert zero.line.as_written == "20 ea 6204-2RS bearings"
    assert zero.valid is False
    assert any(error.code == "quantity_not_positive" for error in zero.errors)
    assert "invalid_quantity" in zero.flags
    assert zero.line.needs_review is True
    assert negative.line.quantity is None or negative.line.quantity < 0 or any(
        error.field == "quantity" for error in negative.errors
    )
    assert negative.line.as_written == "RL159429 x -4"
    assert any(error.code == "quantity_not_positive" for error in negative.errors)


def test_disallowed_unit_returns_structured_error() -> None:
    record = validate_line(_record(unit="crate"))

    assert record.valid is False
    assert record.errors[0].field == "unit"
    assert record.errors[0].code == "invalid_unit"
    assert "invalid_unit" in record.flags
    assert record.line.needs_review is True
    assert record.line.as_written == "20 ea 6204-2RS bearings"


def test_allowed_unit_alias_is_accepted() -> None:
    record = validate_line(_record(unit="boxes"))

    assert record.line.unit == "BX"
    assert record.valid is True


def test_invalid_match_method_is_rejected_and_line_is_kept() -> None:
    record = validate_line(_record(match_method="guess"))

    assert record.line.match_method is None
    assert any(error.code == "invalid_match_method" for error in record.errors)
    assert record.line.as_written == "20 ea 6204-2RS bearings"
    assert record.line.needs_review is True


def test_confidence_outside_range_becomes_null() -> None:
    high = validate_line(_record(confidence=1.4))
    low = validate_line(_record(line=2, confidence=-0.1))

    assert high.line.confidence is None
    assert any(error.code == "invalid_confidence" for error in high.errors)
    assert low.line.confidence is None
    assert any(error.code == "invalid_confidence" for error in low.errors)


def test_unknown_values_are_null_and_not_invented() -> None:
    record = validate_line(
        _record(
            quantity="unknown",
            unit="N/A",
            ridgeline_part_number="unknown",
            match_method="none",
            confidence="unknown",
            note="",
        )
    )

    assert record.line.quantity is None
    assert record.line.unit is None
    assert record.line.ridgeline_part_number is None
    assert record.line.match_method is None
    assert record.line.confidence is None
    assert record.line.note is None
    assert record.line.as_written == "20 ea 6204-2RS bearings"


def test_ambiguous_quantity_stays_null() -> None:
    record = validate_line(_record(quantity="a few", as_written="nitrile gloves L - a few boxes", unit="BX"))

    assert record.line.quantity is None
    assert any(error.code == "ambiguous_quantity" for error in record.errors)
    assert "ambiguous_quantity" in record.flags
    assert record.line.as_written == "nitrile gloves L - a few boxes"


def test_invalid_lines_are_not_removed() -> None:
    result = validate_lines(
        [
            _record(line=1),
            _record(line=2, as_written="bad unit line", unit="pallet", quantity=-1),
            _record(line=3, as_written="RL159429 x 3", match_method="ridgeline_part_number", ridgeline_part_number="RL159429"),
        ]
    )

    assert [line.line for line in result.lines] == [1, 2, 3]
    assert len(result.lines) == 3
    assert result.lines[1].as_written == "bad unit line"
    assert result.valid is False
    assert result.errors
    assert all(isinstance(error.as_dict()["message"], str) for error in result.errors)


def test_schema_line_keeps_null_unknowns() -> None:
    line = RFQLine(line=1, as_written="o-rings 214 buna", quantity=None, unit=None)
    record = validate_line(line)

    assert record.line.quantity is None
    assert record.line.unit is None
    assert record.line.ridgeline_part_number is None
    assert record.line.match_method is None
    assert record.line.confidence is None
    assert record.line.as_written == "o-rings 214 buna"
