"""Vendor Identification — pure lookup against vendors.json."""

from __future__ import annotations

import json
import logging
from typing import Any

from src.repository import vendor_repository
from src.schemas.records import VendorRecord
from src.schemas.tool_result import DetectedFieldResult, ThresholdDecision
from src.tools.base import (
    BaseTool,
    current_sink,
    current_state,
    decide_confidence,
    execute_tool_payload,
    lc_tool,
    propagate_tool_payload,
)
from src.utils.similarity import cosine_similarity

logger = logging.getLogger(__name__)

_TOOL_NAME = "vendor_identification"


def _candidate_text(vendor: VendorRecord) -> str:
    return " ".join(
        part
        for part in (
            vendor.vendor_name,
            vendor.gst_number or "",
            (vendor.contact_details or {}).get("email", ""),
            (vendor.contact_details or {}).get("phone", ""),
            (vendor.contact_details or {}).get("address", ""),
        )
        if part
    )


class VendorTool(BaseTool):
    name = _TOOL_NAME
    required_fields = ["vendor_name", "vendor_id"]
    depends_on: list[str] = []
    description = (
        "Identify the invoice vendor and return the complete verified vendor record. "
        "Required when available_context contains no verified vendor record. "
        "Requires: extracted vendor identifiers (vendor_name, email, GST number, "
        "contact details). Produces: the complete vendor record written to shared state."
    )

    def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        extracted = state["extracted_document"]
        settings = state["settings"]
        vendors = vendor_repository.get_all_vendors()

        best_vendor: VendorRecord | None = None
        best_score = 0.0

        for vendor in vendors:
            if extracted.gst_number and vendor.gst_number == extracted.gst_number:
                logger.debug("vendor matched by GST number: %s", vendor.vendor_id)
                best_vendor, best_score = vendor, 1.0
                break
            email = (vendor.contact_details or {}).get("email", "")
            if (
                extracted.vendor_email
                and email
                and email.lower() == extracted.vendor_email.lower()
            ):
                logger.debug("vendor matched by email: %s", vendor.vendor_id)
                best_vendor, best_score = vendor, 1.0
                break

        if best_vendor is None:
            probes = " ".join(
                p
                for p in (
                    extracted.vendor_name or "",
                    extracted.vendor_email or "",
                    extracted.vendor_contact or "",
                    extracted.gst_number or "",
                )
                if p
            )
            for vendor in vendors:
                score = max(
                    cosine_similarity(probes, _candidate_text(vendor)),
                    cosine_similarity(extracted.vendor_name or "", vendor.vendor_name),
                )
                if score > best_score:
                    best_vendor, best_score = vendor, score
            if best_vendor:
                logger.debug(
                    "vendor matched by similarity: %s (score=%.3f)", best_vendor.vendor_id, best_score
                )

        if best_vendor is None or best_score <= 0.0:
            logger.warning("vendor_not_found for request %s", state.get("request_id"))
            return {
                "unresolved_fields": [
                    {"field_name": "vendor_name", "reason": "vendor_not_found"}
                ],
                "resolved_fields": {
                    _TOOL_NAME: DetectedFieldResult(
                        field_name="vendor_name",
                        value=None,
                        confidence=0.0,
                        decision=ThresholdDecision.REJECTED,
                        reason="vendor_not_found",
                    )
                },
            }

        decision = decide_confidence(best_score, settings, "vendor")
        logger.debug(
            "vendor decision=%s confidence=%.3f vendor_id=%s",
            decision.value, best_score, best_vendor.vendor_id,
        )
        if decision is ThresholdDecision.REJECTED:
            logger.warning(
                "vendor below rejection threshold: confidence=%.3f vendor_id=%s",
                best_score, best_vendor.vendor_id,
            )
        return {
            "resolved_fields": {
                _TOOL_NAME: DetectedFieldResult(
                    field_name="vendor_name",
                    value=best_vendor.model_dump(),
                    confidence=best_score,
                    decision=decision,
                )
            },
            "unresolved_fields": (
                [{"field_name": "vendor_name", "reason": "below_rejection_threshold"}]
                if decision is ThresholdDecision.REJECTED
                else []
            ),
        }


@lc_tool(_TOOL_NAME)
def vendor_identification() -> dict:
    """Identify the invoice vendor and return the complete verified vendor record.

    Required when available_context contains no verified vendor record. Requires:
    extracted vendor identifiers (vendor_name, email, GST number, contact details).
    Produces: the complete vendor record written to shared state.
    If the vendor record is already in available_context, return it directly.
    """
    state = current_state()
    context = state.get("available_context")

    if context is not None and context.vendor is not None:
        logger.debug("vendor_identification skipped — trusted record in available_context")
        payload = {
            "tool": _TOOL_NAME,
            "update": {
                "resolved_fields": {
                    _TOOL_NAME: DetectedFieldResult(
                        field_name="vendor_name",
                        value=context.vendor.model_dump(),
                        confidence=1.0,
                        decision=ThresholdDecision.ACCEPTED,
                    )
                },
                "unresolved_fields": [],
            },
        }
    else:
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
