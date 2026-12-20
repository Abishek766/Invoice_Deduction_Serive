"""Record models mirroring the JSON business data files."""

from __future__ import annotations

from pydantic import BaseModel, Field


class VendorRecord(BaseModel):
    vendor_id: str
    vendor_name: str
    gst_number: str | None = None
    contact_details: dict | None = None
    approval_status: str | None = None
    authorized_representatives: list[str] = Field(default_factory=list)


class PORecord(BaseModel):
    po_id: str
    vendor_id: str
    po_number: str
    po_date: str | None = None
    status: str
    total_amount: float | None = None
    remaining_balance: float | None = None
    tax_rate: float | None = None


class POItemRecord(BaseModel):
    po_item_id: str
    po_id: str
    item_description: str | None = None
    quantity: float = 0.0
    unit_price: float = 0.0
    amount: float | None = None
    invoiced_quantity: float = 0.0

    @property
    def outstanding_quantity(self) -> float:
        return self.quantity - self.invoiced_quantity
