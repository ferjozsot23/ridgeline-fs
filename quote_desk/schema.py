"""Output schema for one processed RFQ (one JSON file per RFQ in outputs/).

Mirrors the format validated by check_submission.py.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MatchMethod = Literal["ridgeline_part_number", "cross_reference", "description", "llm"]

STUB_FLAG = "stub"


class QuoteLine(BaseModel):
    """One requested item, as extracted from the RFQ and matched to the catalog."""

    model_config = ConfigDict(extra="forbid")

    line: int = Field(ge=1, description="1-based position; must run 1, 2, 3...")
    as_written: str = Field(min_length=1, description="Item text exactly as the customer wrote it")
    quantity: int | float | None = Field(description="Requested quantity, null if not stated")
    unit: str | None = Field(description="Unit of measure (Ridgeline unit, e.g. EA, PR, CS)")
    ridgeline_part_number: str | None = Field(description="Matched Ridgeline part, null if no match")
    match_method: MatchMethod | None = Field(description="How the part was matched, null if unmatched")
    confidence: float | None = Field(ge=0, le=1, description="Match confidence 0-1, null if unmatched")
    needs_review: bool = Field(description="True when a human should check this line")
    flags: list[str] = Field(default_factory=list, description='e.g. "discontinued_replaced", "stub"')
    note: str | None = Field(default=None, description="Free-text explanation for the reviewer")


class RFQOutput(BaseModel):
    """The full result for one RFQ. rfq_id must equal the output file's stem."""

    model_config = ConfigDict(extra="forbid")

    rfq_id: str = Field(description='File stem, e.g. "rfq_02_clearwater"')
    customer_id: str | None
    customer_name: str | None = None
    lines: list[QuoteLine] = Field(min_length=1)
    non_item_rows: list[str] = Field(
        default_factory=list, description="Rows that are not line items (delivery notes, headers...)"
    )

    @model_validator(mode="after")
    def _check_lines(self) -> "RFQOutput":
        for i, item in enumerate(self.lines, start=1):
            if item.line != i:
                raise ValueError(f"lines[{i - 1}].line is {item.line}, expected {i}")

        stubs = [item for item in self.lines if STUB_FLAG in item.flags]
        if stubs:
            if len(self.lines) != 1:
                raise ValueError("a stubbed RFQ must have exactly one line")
            stub = stubs[0]
            if not stub.needs_review:
                raise ValueError("a stub line must have needs_review=True")
            if not (stub.note and stub.note.strip()):
                raise ValueError("a stub line needs the reason in note")
        return self
