"""Invoice Validation — header-field presence/signature checks (validation only)."""

from __future__ import annotations

import json
import logging
from typing import Any

from src.schemas.records import VendorRecord
from src.schemas.response import InvoiceValidationResult
from src.schemas.tool_result import DetectedFieldResult, ThresholdDecision
from src.tools.base import (
    BaseTool,
    current_sink,
    current_state,
    execute_tool_payload,
    lc_tool,
    propagate_tool_payload,
)

logger = logging.getLogger(__name__)

_TOOL_NAME = "invoice_validation"


class InvoiceValidationTool(BaseTool):
    name = _TOOL_NAME
    required_fields = ["invoice_number", "invoice_date", "signature"]
    depends_on = ["vendor_identification"]
    description = (
        "Validate the presence and correctness of invoice_number, invoice_date, and "
        "signature (against the vendor's authorised representatives). Requires: a "
        "verified vendor record for signature verification. Does not recover missing "
        "values; flags failures for human review."
    )

    @staticmethod
    def _vendor_record(state: dict[str, Any]):
        context = state.get("available_context")
        if context is not None and context.vendor is not None:
            return context.vendor
        resolved = state.get("resolved_fields", {}).get("vendor_identification")
        if resolved is not None and isinstance(resolved.value, dict):
            return VendorRecord(**resolved.value)
        return None

    def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        extracted = state["extracted_document"]
        vendor = self._vendor_record(state)

        number_check = "passed" if extracted.invoice_number else "failed"
        date_check = "passed" if extracted.invoice_date else "failed"

        signatory = extracted.signature or extracted.authorized_signatory
        if vendor is None:
            signature_check = "unverifiable_no_vendor"
            logger.warning("invoice_validation: signature check skipped — no vendor record")
        elif signatory and signatory in vendor.authorized_representatives:
            signature_check = "passed"
        else:
            signature_check = "failed"
            logger.warning(
                "invoice_validation: signature '%s' not in authorised representatives", signatory
            )

        if number_check == "failed":
            logger.warning("invoice_validation: missing invoice_number")
        if date_check == "failed":
            logger.warning("invoice_validation: missing invoice_date")

        flags_failed = any(
            check in ("failed", "unverifiable_no_vendor")
            for check in (number_check, date_check, signature_check)
        )
        overall = "human_review" if flags_failed else "accepted"
        logger.debug(
            "invoice_validation: number=%s date=%s signature=%s overall=%s",
            number_check, date_check, signature_check, overall,
        )

        result = InvoiceValidationResult(
            invoice_number_check=number_check,  # type: ignore[arg-type]
            invoice_date_check=date_check,  # type: ignore[arg-type]
            signature_check=signature_check,  # type: ignore[arg-type]
            overall_result=overall,  # type: ignore[arg-type]
        )
        decision = (
            ThresholdDecision.ACCEPTED
            if overall == "accepted"
            else ThresholdDecision.HUMAN_REVIEW
        )
        return {
            "invoice_validation": result,
            "resolved_fields": {
                _TOOL_NAME: DetectedFieldResult(
                    field_name="invoice_validation",
                    value=result.model_dump(),
                    confidence=1.0,
                    decision=decision,
                )
            },
        }


@lc_tool(_TOOL_NAME)
def invoice_validation() -> dict:
    """Validate the presence and correctness of invoice_number, invoice_date, and signature.

    Requires: a verified vendor record for signature verification.
    Does not recover missing values; flags failures for human review.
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
