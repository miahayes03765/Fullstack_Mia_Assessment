"""Schema defaults and validation for RFQLine and RFQOutput."""

import pytest
from pydantic import ValidationError

from app.schemas.rfq import RFQLine, RFQOutput


def test_rfq_line_defaults() -> None:
    line = RFQLine(line=1, as_written="20 ea 6204-2RS bearings")

    assert line.quantity is None
    assert line.unit is None
    assert line.ridgeline_part_number is None
    assert line.match_method is None
    assert line.confidence is None
    assert line.needs_review is False
    assert line.flags == []
    assert line.note is None


def test_rfq_line_normalizes_unit_and_part_number() -> None:
    line = RFQLine(
        line=3,
        as_written="RL159429 x 3",
        quantity=3,
        unit="bx",
        ridgeline_part_number="rl159429",
        match_method="ridgeline_part_number",
        confidence=0.98,
    )

    assert line.unit == "BX"
    assert line.ridgeline_part_number == "RL159429"
    assert line.match_method == "ridgeline_part_number"


def test_rfq_line_accepts_notes_alias_and_marks_review() -> None:
    line = RFQLine(
        line=5,
        as_written="Same grease cartridges as last order, 2 cases",
        quantity=2,
        unit="CS",
        flags=["needs_human_review", "needs_human_review", " "],
        notes="Previous order is not in the catalog data.",
    )

    assert line.note == "Previous order is not in the catalog data."
    assert line.flags == ["needs_human_review"]
    assert line.needs_review is True
    assert "note" in line.model_dump()
    assert "notes" not in line.model_dump()


def test_rfq_line_rejects_confidence_outside_range() -> None:
    with pytest.raises(ValidationError):
        RFQLine(line=1, as_written="10 A42 v-belts", confidence=1.2)


def test_rfq_line_rejects_invalid_part_number() -> None:
    with pytest.raises(ValidationError):
        RFQLine(line=1, as_written="APX-BB-6206ZZ", ridgeline_part_number="APX-BB-6206ZZ")


def test_rfq_output_defaults_and_customer_fields() -> None:
    output = RFQOutput(rfq_id="rfq_01_email", customer_id="c1003", customer_name="Mesa Fabrication")

    assert output.customer_id == "C1003"
    assert output.customer_name == "Mesa Fabrication"
    assert output.lines == []
    assert output.non_item_rows == []


def test_rfq_output_requires_sequential_lines() -> None:
    with pytest.raises(ValidationError):
        RFQOutput(
            rfq_id="rfq_01_email",
            customer_id="C1003",
            lines=[
                RFQLine(line=1, as_written="20 ea 6204-2RS bearings"),
                RFQLine(line=3, as_written="10 A42 v-belts"),
            ],
        )


def test_rfq_output_serializes_submission_fields() -> None:
    output = RFQOutput(
        rfq_id="rfq_01_email",
        customer_id="C1003",
        customer_name="Mesa Fabrication",
        lines=[
            RFQLine(
                line=1,
                as_written="20 ea 6204-2RS bearings",
                quantity=20,
                unit="EA",
                ridgeline_part_number="RL171482",
                match_method="description",
                confidence=0.9,
            )
        ],
    )

    payload = output.to_output_dict()
    assert payload["rfq_id"] == "rfq_01_email"
    assert payload["customer_id"] == "C1003"
    assert payload["customer_name"] == "Mesa Fabrication"
    assert payload["lines"][0]["ridgeline_part_number"] == "RL171482"
    assert payload["lines"][0]["line"] == 1
