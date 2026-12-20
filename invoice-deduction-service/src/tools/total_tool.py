"""Total Amount Deduction — quantity-matched expected total with ceilings."""

from __future__ import annotations

import json
import logging
from typing import Any

from src.repository import po_repository
from src.schemas.records import POItemRecord
from src.schemas.tool_result import DetectedFieldResult, ThresholdDecision
from src.tools.base import (
    BaseTool,
    current_sink,
    current_state,
    decide_variance,
    execute_tool_payload,
    lc_tool,
    propagate_tool_payload,
)
from src.utils.similarity import cosine_similarity

logger = logging.getLogger(__name__)

_TOOL_NAME = "total_amount_deduction"


class TotalAmountTool(BaseTool):
    name = _TOOL_NAME
    required_fields = ["total_amount"]
    depends_on = ["po_identification"]
    description = (
        "Calculate and validate the invoice total against the matched PO line items. "
        "Requires: invoice amount details plus verified PO context (line items, "
        "remaining_balance) from po_identification or available_context."
    )

    @staticmethod
    def _load_po(state: dict[str, Any]):
        context = state.get("available_context")
        if context is not None and context.po_context is not None:
            po_context = context.po_context
            items = [
                POItemRecord(**item.model_dump()) if hasattr(item, "model_dump") else item
                for item in po_context.items
            ]
            return {"remaining_balance": po_context.remaining_balance}, items
        resolved = state.get("resolved_fields", {}).get("po_identification")
        if resolved is None or not isinstance(resolved.value, dict):
            return None, None
        po = po_repository.get_po_by_number(resolved.value.get("po_number", ""))
        if po is None:
            return None, None
        return po, po_repository.get_po_items_by_po(po.po_id)

    @staticmethod
    def _invoice_subtotal(state: dict[str, Any]) -> float | None:
        extracted = state["extracted_document"]
        if extracted.subtotal is not None:
            return extracted.subtotal
        if extracted.items:
            return sum(
                (item.quantity or 0.0) * (item.unit_price or 0.0)
                for item in extracted.items
            )
        return None

    @staticmethod
    def _get_ancillary_charges(extracted: Any) -> tuple[float, dict[str, Any]]:
        """Extract ancillary charges (discount, freight, miscellaneous).
        
        Returns:
            (adjusted_total_offset, charges_detail)
            where adjusted_total_offset = freight + misc - discount
        """
        charges = {
            "discount_amount": getattr(extracted, "discount_amount", None) or 0.0,
            "freight_charge": getattr(extracted, "freight_charge", None) or 0.0,
            "miscellaneous_charges": getattr(extracted, "miscellaneous_charges", None) or 0.0,
        }
        
        # adjusted_total = subtotal + freight + misc - discount
        offset = charges["freight_charge"] + charges["miscellaneous_charges"] - charges["discount_amount"]
        
        return offset, charges

    @staticmethod
    def _generate_ancillary_remarks(charges: dict[str, Any]) -> str | None:
        """Generate LLM-friendly remarks about ancillary charges included in total."""
        has_charges = any(charges.values())
        if not has_charges:
            return None
        
        remarks_parts = []
        if charges["discount_amount"] > 0:
            remarks_parts.append(f"discount of {charges['discount_amount']}")
        if charges["freight_charge"] > 0:
            remarks_parts.append(f"freight charge of {charges['freight_charge']}")
        if charges["miscellaneous_charges"] > 0:
            remarks_parts.append(f"miscellaneous charges of {charges['miscellaneous_charges']}")
        
        if remarks_parts:
            charges_text = ", ".join(remarks_parts)
            return f"Total amount includes: {charges_text}. This is a computed replacement total validated against PO line items."
        
        return None

    def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        settings = state["settings"]
        extracted = state["extracted_document"]

        po, po_items = self._load_po(state)
        if po is None:
            logger.warning("total_deduction: po_context_missing (request=%s)", state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "total_amount", "reason": "po_context_missing"}
                ]
            }

        invoice_subtotal = self._invoice_subtotal(state)
        if invoice_subtotal is None or not extracted.items:
            logger.warning("total_deduction: invoice_items_absent (request=%s)", state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "total_amount", "reason": "invoice_items_absent"}
                ]
            }

        po_expected_amount = 0.0
        for invoice_item in extracted.items:
            description = invoice_item.description or ""
            matched = max(
                po_items,
                key=lambda candidate: cosine_similarity(
                    description, candidate.item_description or ""
                ),
                default=None,
            )
            if matched is None:
                continue
            if (invoice_item.quantity or 0.0) > matched.outstanding_quantity:
                logger.warning(
                    "invoice_quantity_exceeds_po_outstanding: item='%s' invoiced=%.1f outstanding=%.1f",
                    description, invoice_item.quantity or 0.0, matched.outstanding_quantity,
                )
                return {
                    "unresolved_fields": [
                        {
                            "field_name": "total_amount",
                            "reason": "invoice_quantity_exceeds_po_outstanding",
                        }
                    ]
                }
            po_expected_amount += (invoice_item.quantity or 0.0) * matched.unit_price

        remaining_balance = (
            po.get("remaining_balance")
            if isinstance(po, dict)
            else getattr(po, "remaining_balance", None)
        )
        if remaining_balance is not None and invoice_subtotal > remaining_balance:
            logger.warning(
                "invoice_exceeds_po_balance: subtotal=%.2f balance=%.2f", invoice_subtotal, remaining_balance
            )
            return {
                "unresolved_fields": [
                    {"field_name": "total_amount", "reason": "invoice_exceeds_po_balance"}
                ]
            }

        if po_expected_amount <= 0:
            logger.warning("total_deduction: po_expected_amount_undeterminable")
            return {
                "unresolved_fields": [
                    {"field_name": "total_amount", "reason": "po_expected_amount_undeterminable"}
                ]
            }

        # Extract ancillary charges
        ancillary_offset, charges = self._get_ancillary_charges(extracted)
        adjusted_po_expected = po_expected_amount + ancillary_offset
        
        logger.debug(
            "total: invoice_subtotal=%.2f po_expected=%.2f ancillary_offset=%.2f adjusted=%.2f remaining_balance=%s",
            invoice_subtotal, po_expected_amount, ancillary_offset, adjusted_po_expected, remaining_balance,
        )

        value: dict[str, Any] = {
            "invoice_subtotal": invoice_subtotal,
            "po_expected_amount": po_expected_amount,
            "ancillary_charges": charges,
            "adjusted_po_expected": adjusted_po_expected,
            "remaining_balance": remaining_balance,
            "variance": None,
            "includes_ancillary_charges": any(charges.values()),
        }

        ancillary_remarks = self._generate_ancillary_remarks(charges)

        if extracted.total_amount is None:
            # Total missing: use adjusted PO expected amount
            value["validation_result"] = "computed"
            decision = ThresholdDecision.ACCEPTED
            detected_value: Any = adjusted_po_expected
            approval_note = f"Computed total amount: {adjusted_po_expected}. {ancillary_remarks or 'Based on matched PO line items.'}"
            logger.debug("total_amount absent — returning computed adjusted=%.2f", adjusted_po_expected)
        else:
            # Total present: validate against adjusted expected amount
            variance = abs(invoice_subtotal - adjusted_po_expected) / adjusted_po_expected
            decision = decide_variance(variance, settings)
            value["variance"] = variance
            value["validation_result"] = decision.value
            detected_value = extracted.total_amount
            
            if ancillary_remarks:
                approval_note = f"Total includes ancillary charges. {ancillary_remarks} Variance: {variance:.2%}"
            else:
                approval_note = f"Total validated. Variance: {variance:.2%}" if variance > 0 else "Total matches PO expected amount."
            
            logger.debug("total variance=%.4f decision=%s", variance, decision.value)
            if decision is ThresholdDecision.REJECTED:
                logger.warning(
                    "total variance above rejection threshold: %.4f > %.4f",
                    variance, settings.variance_rejection_threshold,
                )

        value["approval_note"] = approval_note

        return {
            "resolved_fields": {
                _TOOL_NAME: DetectedFieldResult(
                    field_name="total_amount",
                    value={"total_amount": detected_value, **value},
                    confidence=1.0,
                    decision=decision,
                    approval_note=approval_note,  # For approval layer
                )
            },
            "unresolved_fields": (
                [{"field_name": "total_amount", "reason": "variance_above_rejection"}]
                if decision is ThresholdDecision.REJECTED
                else []
            ),
        }


@lc_tool(_TOOL_NAME)
def total_amount_deduction() -> dict:
    """Calculate and validate the invoice total against the matched PO line items.

    Requires: invoice amount details plus verified PO context (line items,
    remaining_balance) from po_identification or available_context.
    """
    state = current_state()
    payload = execute_tool_payload(_TOOL_NAME, state)
    propagate_tool_payload(state, payload)
    current_sink().append(payload)
    # Serialize DetectedFieldResult models to dicts before JSON encoding
    update = payload["update"]
    serializable_update = {
        "resolved_fields": {
            tool_name: (result.model_dump() if hasattr(result, "model_dump") else result)
            for tool_name, result in update.get("resolved_fields", {}).items()
        },
        "unresolved_fields": update.get("unresolved_fields", []),
    }
    return serializable_update
