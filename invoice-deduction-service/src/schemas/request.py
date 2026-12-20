"""Request schemas for POST /Deduction."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from src.schemas.records import POItemRecord, VendorRecord


class ExtractedItem(BaseModel):
    description: str | None = None
    quantity: float | None = None
    unit_price: float | None = None
    amount: float | None = None


class ExtractedDocument(BaseModel):
    model_config = ConfigDict(extra="allow")  # invoices vary widely in structure

    invoice_number: str | None = None
    invoice_date: str | None = None
    vendor_name: str | None = None
    vendor_email: str | None = None
    vendor_contact: str | None = None
    gst_number: str | None = None  # strong exact-match key for the Vendor Tool
    po_number: str | None = None  # raw PO number; NOT verified PO context
    signature: str | None = None
    authorized_signatory: str | None = None
    tax_amount: float | None = None
    tax_rate: float | None = None
    total_amount: float | None = None
    subtotal: float | None = None
    items: list[ExtractedItem] = Field(default_factory=list)


class VerifiedPOContext(BaseModel):
    """PO record verified upstream by Service 1; presence skips PO Identification."""

    po_number: str
    status: str
    remaining_balance: float
    tax_rate: float | None = None
    items: list[POItemRecord] = Field(default_factory=list)


class AvailableContext(BaseModel):
    """Trusted, pre-verified data supplied by Service 1; consumed as-is."""

    vendor: VendorRecord | None = None
    po_context: VerifiedPOContext | None = None


class DeductionRequest(BaseModel):
    request_id: str = Field(..., min_length=1)
    missing_fields: list[str] = Field(..., min_length=1)
    extracted_document: ExtractedDocument
    available_context: AvailableContext | None = None
