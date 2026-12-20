"""Response schemas serialised into the final SSE event."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from src.schemas.records import VendorRecord, POItemRecord  # re-exported inputs


class DetectedField(BaseModel):
    value: Any
    confidence: float = Field(..., ge=0.0, le=1.0)


class UnresolvedField(BaseModel):
    field_name: str
    reason: str


class InvoiceValidationResult(BaseModel):
    invoice_number_check: Literal["passed", "failed"]
    invoice_date_check: Literal["passed", "failed"]
    signature_check: Literal["passed", "failed", "unverifiable_no_vendor"]
    overall_result: Literal["accepted", "human_review"]


class DeductionResult(BaseModel):
    """Internal aggregate produced by final_node and serialised by the API layer."""

    request_id: str
    decision: Literal["completed", "human_review", "rejected"]
    detected_fields: dict[str, DetectedField]
    unresolved_fields: list[UnresolvedField] = Field(default_factory=list)
    invoice_validation: InvoiceValidationResult | None = None
    remarks: str | None = None


class DeductionSuccess(BaseModel):
    request_id: str
    status: Literal["completed"]
    detected_fields: dict[str, DetectedField]
    unresolved_fields: list[UnresolvedField] = Field(default_factory=list)
    invoice_validation: InvoiceValidationResult | None = None
    remarks: str | None = None


class DeductionBusinessOutcome(BaseModel):
    request_id: str
    status: Literal["human_review", "rejected"]
    detected_fields: dict[str, DetectedField]
    unresolved_fields: list[UnresolvedField] = Field(default_factory=list)
    invoice_validation: InvoiceValidationResult | None = None
    remarks: str | None = None


class ErrorResponse(BaseModel):
    error: str
    message: str
