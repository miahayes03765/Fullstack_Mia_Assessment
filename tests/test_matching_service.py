"""Unit tests for exact, cross-reference, description, ambiguous, unknown, and discontinued matching."""

from __future__ import annotations

from pathlib import Path

from app.schemas.rfq import RFQLine
from app.services.matching_service import MatchingCatalog, match_line

ROOT = Path(__file__).resolve().parent.parent


def _line(text: str, description: str | None = None, note: str | None = None) -> tuple[RFQLine, str | None]:
    return (
        RFQLine(
            line=1,
            as_written=text,
            quantity=1,
            unit=None,
            note=note,
        ),
        description if description is not None else text,
    )


def test_exact_ridgeline_part_number_match() -> None:
    line, description = _line("RL159429 x 3")
    matched = match_line(line, description)

    assert matched.as_written == "RL159429 x 3"
    assert matched.ridgeline_part_number == "RL159429"
    assert matched.match_method == "ridgeline_part_number"
    assert matched.confidence == 0.99
    assert matched.needs_review is False
    assert matched.flags == []


def test_exact_match_rejects_unknown_ridgeline_part() -> None:
    line, description = _line("RL000001 x 2")
    matched = match_line(line, description)

    assert matched.ridgeline_part_number is None
    assert matched.match_method is None
    assert matched.needs_review is True
    assert "not_carried" in matched.flags
    assert matched.note is not None
    assert "does not exist" in matched.note


def test_cross_reference_match_verifies_catalog_part() -> None:
    line, description = _line("APX-BB-6206ZZ", "Ball bearing 6206 ZZ shielded")
    matched = match_line(line, description)

    assert matched.ridgeline_part_number == "RL178907"
    assert matched.match_method == "cross_reference"
    assert matched.confidence == 0.95
    assert matched.needs_review is False


def test_cross_reference_falls_through_when_part_is_absent() -> None:
    line, description = _line("APX-FL-HE10", "Hyd. return element 10 micron cellulose")
    matched = match_line(line, description)

    assert matched.ridgeline_part_number == "RL194646"
    assert matched.match_method == "description"
    assert matched.confidence is not None
    assert matched.confidence >= 0.80
    assert matched.note is not None
    assert "description" in matched.note


def test_description_match_uses_attributes() -> None:
    line, description = _line("20 ea 6204-2RS bearings")
    matched = match_line(line, description)

    assert matched.ridgeline_part_number == "RL171482"
    assert matched.match_method == "description"
    assert matched.confidence is not None
    assert matched.confidence >= 0.80
    assert matched.needs_review is False

    belt, belt_description = _line("10 A42 v-belts")
    belt_match = match_line(belt, belt_description)
    assert belt_match.ridgeline_part_number == "RL112676"
    assert belt_match.match_method == "description"


def test_ambiguous_description_abstains() -> None:
    line, description = _line("6204 bearings")
    matched = match_line(line, description)

    assert matched.ridgeline_part_number is None
    assert matched.match_method is None
    assert matched.needs_review is True
    assert "ambiguous_match" in matched.flags or "unresolved_product" in matched.flags


def test_ambiguous_cross_reference_abstains_without_attributes() -> None:
    line, description = _line("NF-610338")
    matched = match_line(line, description)

    assert matched.ridgeline_part_number is None
    assert matched.needs_review is True
    assert "ambiguous_match" in matched.flags


def test_unknown_product_is_not_invented() -> None:
    line, description = _line("NF-999120 Chlorine residual test kit", "Chlorine residual test kit")
    matched = match_line(line, description)

    assert matched.ridgeline_part_number is None
    assert matched.match_method is None
    assert matched.needs_review is True
    assert "not_carried" in matched.flags


def test_discontinued_product_returns_active_replacement() -> None:
    line, description = _line("APX-HF-JIC08-90", "JIC -08 x 1/2 NPT 90 elbow")
    matched = match_line(line, description)

    assert matched.ridgeline_part_number == "RL120374"
    assert matched.match_method == "cross_reference"
    assert "discontinued_replaced" in matched.flags
    assert matched.needs_review is True
    assert matched.note is not None
    assert "RL150432" in matched.note
    assert "RL120374" in matched.note
    assert matched.as_written == "APX-HF-JIC08-90"


def test_unavailable_replacement_is_marked_unavailable() -> None:
    catalog = MatchingCatalog()
    discontinued = catalog.by_part["RL150432"]
    catalog.by_part["RL120374"] = discontinued.__class__(
        part_number="RL120374",
        description=catalog.by_part["RL120374"].description,
        category=catalog.by_part["RL120374"].category,
        unit=catalog.by_part["RL120374"].unit,
        status="discontinued",
        replaced_by="",
    )
    line, description = _line("RL150432")
    matched = match_line(line, description, catalog)

    assert matched.ridgeline_part_number is None
    assert matched.needs_review is True
    assert "unavailable" in matched.flags


def test_forwarded_correction_uses_requested_specification() -> None:
    line, description = _line(
        "3 HP TEFC motor, 1800 rpm, 3 phase - qty 2",
        note="Later instruction changes the motor from 3 HP to 5 HP. Original line text is preserved.",
    )
    matched = match_line(line, description)

    assert matched.as_written.startswith("3 HP")
    assert matched.ridgeline_part_number == "RL110322"
    assert matched.match_method == "description"


def test_matching_does_not_use_prices_or_answer_keys() -> None:
    source = (ROOT / "app" / "services" / "matching_service.py").read_text(encoding="utf-8")
    assert "list_price" not in source
    assert "answer_key" not in source
    assert "approve" not in source.lower()
