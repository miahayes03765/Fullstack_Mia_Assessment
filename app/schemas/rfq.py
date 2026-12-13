"""Validated RFQ line and quote output models."""

from __future__ import annotations

import re
from enum import Enum
from typing import Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

PART_NUMBER_RE = re.compile(r"^RL\d+$")
CUSTOMER_ID_RE = re.compile(r"^C\d+$")


class MatchMethod(str, Enum):
    """How a requested item was mapped to a Ridgeline catalog part."""

    RIDGELINE_PART_NUMBER = "ridgeline_part_number"
    CROSS_REFERENCE = "cross_reference"
    DESCRIPTION = "description"
    LLM = "llm"


class RFQLine(BaseModel):
    """One extracted RFQ item, including match result and review state."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        populate_by_name=True,
        use_enum_values=True,
    )

    line: int = Field(..., ge=1, description="1-based position of this item on the RFQ")
    as_written: str = Field(..., min_length=1, description="Customer text for this line")
    quantity: Optional[float] = Field(default=None, ge=0)
    unit: Optional[str] = Field(default=None, description="Normalized unit of measure, such as EA or BX")
    ridgeline_part_number: Optional[str] = Field(default=None)
    match_method: Optional[MatchMethod] = Field(default=None)
    confidence: Optional[float] = Field(default=None, ge=0, le=1)
    needs_review: bool = False
    flags: list[str] = Field(default_factory=list)
    note: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("note", "notes"),
        description="Reviewer note. Accepts notes as an input alias and stores note.",
    )

    @field_validator("quantity", mode="before")
    @classmethod
    def reject_boolean_quantity(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("quantity must be a number or null")
        return value

    @field_validator("unit", mode="before")
    @classmethod
    def normalize_unit(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("unit must be a string or null")
        cleaned = value.strip().upper()
        return cleaned or None

    @field_validator("ridgeline_part_number", mode="before")
    @classmethod
    def normalize_part_number(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("ridgeline_part_number must be a string or null")
        cleaned = value.strip().upper()
        if not cleaned:
            return None
        if not PART_NUMBER_RE.fullmatch(cleaned):
            raise ValueError("ridgeline_part_number must look like RL followed by digits")
        return cleaned

    @field_validator("flags")
    @classmethod
    def normalize_flags(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        cleaned: list[str] = []
        for flag in value:
            item = flag.strip()
            if item and item not in seen:
                seen.add(item)
                cleaned.append(item)
        return cleaned

    @field_validator("note", mode="before")
    @classmethod
    def empty_note_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def apply_review_rules(self) -> "RFQLine":
        if self.flags:
            self.needs_review = True
        if "stub" in self.flags and not (self.note and self.note.strip()):
            raise ValueError("a stub line needs the reason in note")
        if self.ridgeline_part_number is None and self.match_method is not None:
            raise ValueError("match_method requires a ridgeline_part_number")
        return self


class RFQOutput(BaseModel):
    """Structured quote result for one RFQ."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        populate_by_name=True,
    )

    rfq_id: str = Field(..., min_length=1)
    customer_id: Optional[str] = None
    customer_name: Optional[str] = Field(
        default=None,
        description="Customer that the RFQ is quoted for",
    )
    lines: list[RFQLine] = Field(default_factory=list)
    non_item_rows: list[str] = Field(default_factory=list)

    @field_validator("customer_id", mode="before")
    @classmethod
    def normalize_customer_id(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("customer_id must be a string or null")
        cleaned = value.strip().upper()
        if not cleaned:
            return None
        if not CUSTOMER_ID_RE.fullmatch(cleaned):
            raise ValueError("customer_id must look like C followed by digits")
        return cleaned

    @field_validator("customer_name", mode="before")
    @classmethod
    def empty_customer_name_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("non_item_rows")
    @classmethod
    def drop_blank_non_item_rows(cls, value: list[str]) -> list[str]:
        return [row.strip() for row in value if isinstance(row, str) and row.strip()]

    @model_validator(mode="after")
    def lines_are_sequential(self) -> "RFQOutput":
        for index, item in enumerate(self.lines, start=1):
            if item.line != index:
                raise ValueError(
                    f"line numbers must be sequential starting at 1; expected {index}, got {item.line}"
                )
        return self

    def to_output_dict(self) -> dict:
        """Return JSON-ready output using the submission field names."""
        return self.model_dump(mode="json")
