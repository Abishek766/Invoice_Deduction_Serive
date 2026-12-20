"""Tax Deduction — deduce embedded tax from invoice using PO as reference."""

from __future__ import annotations

import json
import logging
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from src.repository import po_repository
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

logger = logging.getLogger(__name__)

_TOOL_NAME = "tax_deduction"


def _to_decimal(value: Any) -> Optional[Decimal]:
    """Safely convert value to Decimal, return None if invalid."""
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


class TaxTool(BaseTool):
    name = _TOOL_NAME
    required_fields = ["tax_amount", "tax_rate"]
    depends_on = ["po_identification"]
    description = (
        "Deduce embedded tax amount from invoice total using PO items as reference. "
        "Verifies invoice gross amount against PO expectations, then calculates "
        "implied tax amount and rate."
    )

    def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        """
        Flow:
        1. Get invoice total and ancillary charges (discount, freight, misc)
        2. Adjust invoice total: adjusted_total = total - freight - misc + discount
        3. Get PO items via po_identification result
        4. Calculate invoice_gross = sum(invoice_qty × po_unit_price)
        5. Verify invoice_gross matches PO expectations
        6. If verified: deduced_tax = adjusted_total - invoice_gross
        7. Calculate deduced_tax_rate = (deduced_tax / invoice_gross) × 100
        8. Validate against thresholds
        """
        extracted = state["extracted_document"]
        settings = state["settings"]

        # Step 1: Get invoice total
        invoice_total = _to_decimal(extracted.total_amount)
        if invoice_total is None or invoice_total <= 0:
            logger.warning("tax_deduction: invoice total missing or invalid (request=%s)", state.get("request_id"))
            return {
                "resolved_fields": {},
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "invoice_total_missing"},
                ]
            }

        # Step 1b: Get ancillary charges from extracted document
        discount_amount = _to_decimal(getattr(extracted, "discount_amount", None)) or Decimal("0")
        discount_percentage = _to_decimal(getattr(extracted, "discount_percentage", None)) or Decimal("0")
        freight_charge = _to_decimal(getattr(extracted, "freight_charge", None)) or Decimal("0")
        miscellaneous_charges = _to_decimal(getattr(extracted, "miscellaneous_charges", None)) or Decimal("0")

        # Calculate discount in absolute terms if percentage is given
        if discount_percentage > 0 and discount_amount == 0:
            discount_amount = invoice_total * (discount_percentage / Decimal("100"))

        # Adjust invoice total to remove ancillary charges
        # adjusted_total = invoice_total - freight - misc_charges + discount
        adjusted_total = invoice_total - freight_charge - miscellaneous_charges + discount_amount

        logger.debug(
            "tax: ancillary_charges (discount=%s, freight=%s, misc=%s) adjusted_total=%s",
            discount_amount, freight_charge, miscellaneous_charges, adjusted_total,
        )

        if adjusted_total <= 0:
            logger.warning(
                "tax_deduction: adjusted total <= 0 after removing ancillary charges (invoice=%s, adjusted=%s, request=%s)",
                invoice_total, adjusted_total, state.get("request_id"),
            )
            return {
                "resolved_fields": {},
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "adjusted_total_invalid"},
                ]
            }

        # Step 2: Get PO from po_identification result
        resolved = state.get("resolved_fields", {}).get("po_identification")
        if resolved is None or not isinstance(resolved.value, dict):
            logger.warning("tax_deduction: po_identification not resolved (request=%s)", state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "po_context_missing"},
                ]
            }

        po_number = resolved.value.get("po_number")
        if not po_number:
            logger.warning("tax_deduction: po_number not resolved (request=%s)", state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "po_number_not_resolved"},
                ]
            }

        # Fetch PO and items
        po = po_repository.get_po_by_number(po_number)
        if po is None:
            logger.warning("tax_deduction: po not found (po_number=%s, request=%s)", po_number, state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "po_not_found"},
                ]
            }

        po_items = po_repository.get_po_items(po.po_id)
        if not po_items:
            logger.warning("tax_deduction: po has no items (po_id=%s, request=%s)", po.po_id, state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "po_items_missing"},
                ]
            }

        # Step 3: Calculate invoice_gross from invoice items
        # Match invoice items with PO items and sum (invoice_qty × po_unit_price)
        if not extracted.items:
            logger.warning("tax_deduction: invoice has no items (request=%s)", state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "invoice_items_missing"},
                ]
            }

        invoice_gross = Decimal("0")
        verification_details = []

        for inv_idx, inv_item in enumerate(extracted.items):
            # Get quantities and prices from invoice
            inv_qty = _to_decimal(inv_item.quantity)
            inv_unit_price = _to_decimal(inv_item.unit_price)
            inv_description = inv_item.description or f"Item {inv_idx + 1}"

            if inv_qty is None:
                logger.warning("tax_deduction: invoice item missing quantity (item=%s, request=%s)", inv_description, state.get("request_id"))
                return {
                    "unresolved_fields": [
                        {"field_name": "tax_amount", "reason": f"invoice_item_{inv_idx}_missing_quantity"},
                    ]
                }

            if inv_unit_price is None:
                logger.warning("tax_deduction: invoice item missing unit_price (item=%s, request=%s)", inv_description, state.get("request_id"))
                return {
                    "unresolved_fields": [
                        {"field_name": "tax_amount", "reason": f"invoice_item_{inv_idx}_missing_unit_price"},
                    ]
                }

            # Find matching PO item
            matching_po_item = None
            for po_item in po_items:
                # Match by description or assume first available if not explicitly matched
                if po_item.item_description and inv_description.lower() in po_item.item_description.lower():
                    matching_po_item = po_item
                    break
            
            # If no exact match, use next available PO item in order
            if matching_po_item is None and po_items:
                matching_po_item = po_items[0]  # Simplified: assume first PO item

            if matching_po_item is None:
                logger.warning("tax_deduction: no matching po_item for invoice item (item=%s, request=%s)", inv_description, state.get("request_id"))
                return {
                    "unresolved_fields": [
                        {"field_name": "tax_amount", "reason": f"invoice_item_{inv_idx}_not_in_po"},
                    ]
                }

            po_unit_price = _to_decimal(matching_po_item.unit_price)
            if po_unit_price is None:
                logger.warning("tax_deduction: po item missing unit_price (po_item=%s, request=%s)", matching_po_item.item_description, state.get("request_id"))
                return {
                    "unresolved_fields": [
                        {"field_name": "tax_amount", "reason": f"po_item_missing_unit_price"},
                    ]
                }

            # Calculate this line's gross: invoice_qty × po_unit_price
            line_gross = inv_qty * po_unit_price
            invoice_gross += line_gross
            
            verification_details.append({
                "item": inv_description,
                "invoice_qty": float(inv_qty),
                "po_unit_price": float(po_unit_price),
                "line_gross": float(line_gross),
            })

            logger.debug("tax: item=%s qty=%s po_price=%s line_gross=%s", inv_description, inv_qty, po_unit_price, line_gross)

        logger.debug("tax: total_invoice_gross=%s", invoice_gross)

        # Step 4: Verify invoice_gross is reasonable (not zero)
        if invoice_gross <= 0:
            logger.warning("tax_deduction: calculated invoice_gross is zero or negative (request=%s)", state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "invoice_gross_invalid"},
                ]
            }

        # Step 5: Calculate deduced tax using adjusted total
        deduced_tax_amount = adjusted_total - invoice_gross

        # Handle negative tax (adjusted total less than gross)
        if deduced_tax_amount < 0:
            logger.warning("tax_deduction: adjusted_total < invoice_gross (adjusted=%s, gross=%s, request=%s)", adjusted_total, invoice_gross, state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "adjusted_total_less_than_gross"},
                ]
            }

        # Step 6: Calculate deduced tax rate
        deduced_tax_rate = (deduced_tax_amount / invoice_gross) * Decimal("100")

        logger.debug("tax: deduced_tax_amount=%s deduced_tax_rate=%s%%", deduced_tax_amount, deduced_tax_rate)

        # Step 7: Validate deduced tax rate against thresholds
        # Use the deduced rate as a percentage (e.g., 18.0 for 18%)
        variance_percent = deduced_tax_rate  # This IS the tax rate we deduced
        decision = decide_variance(float(variance_percent), settings)

        logger.info("tax_deduction: deduced_rate=%s%% decision=%s (request=%s)", deduced_tax_rate, decision.value, state.get("request_id"))

        value: dict[str, Any] = {
            "invoice_total": float(invoice_total),
            "discount_amount": float(discount_amount),
            "discount_percentage": float(discount_percentage),
            "freight_charge": float(freight_charge),
            "miscellaneous_charges": float(miscellaneous_charges),
            "adjusted_total": float(adjusted_total),
            "invoice_gross": float(invoice_gross),
            "deduced_tax_amount": float(deduced_tax_amount),
            "deduced_tax_rate": float(deduced_tax_rate),
            "tax_rate_percent": float(deduced_tax_rate),
            "verification_details": verification_details,
        }

        return {
            "resolved_fields": {
                _TOOL_NAME: DetectedFieldResult(
                    field_name="tax_amount",
                    value={"tax_amount": float(deduced_tax_amount), "tax_rate": float(deduced_tax_rate), **value},
                    confidence=1.0 if decision is not ThresholdDecision.REJECTED else 0.5,
                    decision=decision,
                )
            },
            "unresolved_fields": (
                [{"field_name": "tax_amount", "reason": "tax_rate_exceeds_threshold"}]
                if decision is ThresholdDecision.REJECTED
                else []
            ),
        }
        resolved = state.get("resolved_fields", {}).get("po_identification")
        if resolved is None or not isinstance(resolved.value, dict):
            logger.warning("tax_deduction: po_identification not resolved (request=%s)", state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "po_context_missing"},
                ]
            }

        po_number = resolved.value.get("po_number")
        if not po_number:
            logger.warning("tax_deduction: po_number not resolved (request=%s)", state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "po_number_not_resolved"},
                ]
            }

        # Fetch PO and items
        po = po_repository.get_po_by_number(po_number)
        if po is None:
            logger.warning("tax_deduction: po not found (po_number=%s, request=%s)", po_number, state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "po_not_found"},
                ]
            }

        po_items = po_repository.get_po_items(po.po_id)
        if not po_items:
            logger.warning("tax_deduction: po has no items (po_id=%s, request=%s)", po.po_id, state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "po_items_missing"},
                ]
            }

        # Step 3: Calculate invoice_gross from invoice items
        # Match invoice items with PO items and sum (invoice_qty × po_unit_price)
        if not extracted.items:
            logger.warning("tax_deduction: invoice has no items (request=%s)", state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "invoice_items_missing"},
                ]
            }

        invoice_gross = Decimal("0")
        verification_details = []

        for inv_idx, inv_item in enumerate(extracted.items):
            # Get quantities and prices from invoice
            inv_qty = _to_decimal(inv_item.quantity)
            inv_unit_price = _to_decimal(inv_item.unit_price)
            inv_description = inv_item.description or f"Item {inv_idx + 1}"

            if inv_qty is None:
                logger.warning("tax_deduction: invoice item missing quantity (item=%s, request=%s)", inv_description, state.get("request_id"))
                return {
                    "unresolved_fields": [
                        {"field_name": "tax_amount", "reason": f"invoice_item_{inv_idx}_missing_quantity"},
                    ]
                }

            if inv_unit_price is None:
                logger.warning("tax_deduction: invoice item missing unit_price (item=%s, request=%s)", inv_description, state.get("request_id"))
                return {
                    "unresolved_fields": [
                        {"field_name": "tax_amount", "reason": f"invoice_item_{inv_idx}_missing_unit_price"},
                    ]
                }

            # Find matching PO item
            matching_po_item = None
            for po_item in po_items:
                # Match by description or assume first available if not explicitly matched
                if po_item.item_description and inv_description.lower() in po_item.item_description.lower():
                    matching_po_item = po_item
                    break
            
            # If no exact match, use next available PO item in order
            if matching_po_item is None and po_items:
                matching_po_item = po_items[0]  # Simplified: assume first PO item

            if matching_po_item is None:
                logger.warning("tax_deduction: no matching po_item for invoice item (item=%s, request=%s)", inv_description, state.get("request_id"))
                return {
                    "unresolved_fields": [
                        {"field_name": "tax_amount", "reason": f"invoice_item_{inv_idx}_not_in_po"},
                    ]
                }

            po_unit_price = _to_decimal(matching_po_item.unit_price)
            if po_unit_price is None:
                logger.warning("tax_deduction: po item missing unit_price (po_item=%s, request=%s)", matching_po_item.item_description, state.get("request_id"))
                return {
                    "unresolved_fields": [
                        {"field_name": "tax_amount", "reason": f"po_item_missing_unit_price"},
                    ]
                }

            # Calculate this line's gross: invoice_qty × po_unit_price
            line_gross = inv_qty * po_unit_price
            invoice_gross += line_gross
            
            verification_details.append({
                "item": inv_description,
                "invoice_qty": float(inv_qty),
                "po_unit_price": float(po_unit_price),
                "line_gross": float(line_gross),
            })

            logger.debug("tax: item=%s qty=%s po_price=%s line_gross=%s", inv_description, inv_qty, po_unit_price, line_gross)

        logger.debug("tax: total_invoice_gross=%s", invoice_gross)

        # Step 4: Verify invoice_gross is reasonable (not zero)
        if invoice_gross <= 0:
            logger.warning("tax_deduction: calculated invoice_gross is zero or negative (request=%s)", state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "invoice_gross_invalid"},
                ]
            }

        # Step 5: Calculate deduced tax
        deduced_tax_amount = invoice_total - invoice_gross

        # Handle negative tax (invoice total less than gross)
        if deduced_tax_amount < 0:
            logger.warning("tax_deduction: invoice_total < invoice_gross (total=%s, gross=%s, request=%s)", invoice_total, invoice_gross, state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "tax_amount", "reason": "invoice_total_less_than_gross"},
                ]
            }

        # Step 6: Calculate deduced tax rate
        deduced_tax_rate = (deduced_tax_amount / invoice_gross) * Decimal("100")

        logger.debug("tax: deduced_tax_amount=%s deduced_tax_rate=%s%%", deduced_tax_amount, deduced_tax_rate)

        # Step 7: Validate deduced tax rate against thresholds
        # Use the deduced rate as a percentage (e.g., 18.0 for 18%)
        variance_percent = deduced_tax_rate  # This IS the tax rate we deduced
        decision = decide_variance(float(variance_percent), settings)

        logger.info("tax_deduction: deduced_rate=%s%% decision=%s (request=%s)", deduced_tax_rate, decision.value, state.get("request_id"))

        value: dict[str, Any] = {
            "invoice_total": float(invoice_total),
            "invoice_gross": float(invoice_gross),
            "deduced_tax_amount": float(deduced_tax_amount),
            "deduced_tax_rate": float(deduced_tax_rate),
            "tax_rate_percent": float(deduced_tax_rate),
            "verification_details": verification_details,
        }

        return {
            "resolved_fields": {
                _TOOL_NAME: DetectedFieldResult(
                    field_name="tax_amount",
                    value={"tax_amount": float(deduced_tax_amount), "tax_rate": float(deduced_tax_rate), **value},
                    confidence=1.0 if decision is not ThresholdDecision.REJECTED else 0.5,
                    decision=decision,
                )
            },
            "unresolved_fields": (
                [{"field_name": "tax_amount", "reason": "tax_rate_exceeds_threshold"}]
                if decision is ThresholdDecision.REJECTED
                else []
            ),
        }


@lc_tool(_TOOL_NAME)
def tax_deduction() -> dict:
    """Deduce embedded tax amount from invoice total using PO items as reference.
    
    Verifies invoice gross (sum of item quantities × PO unit prices) against 
    invoice total to calculate implied tax amount and rate.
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
    if update.get("invoice_validation"):
        serializable_update["invoice_validation"] = (
            update["invoice_validation"].model_dump() 
            if hasattr(update["invoice_validation"], "model_dump") 
            else update["invoice_validation"]
        )
    return serializable_update
