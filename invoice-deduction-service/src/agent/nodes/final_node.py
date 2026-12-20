"""Final node — aggregation, thresholds, and the coverage safety net."""

from __future__ import annotations

import logging
from typing import Any

from src.schemas.response import DeductionResult, DetectedField, InvoiceValidationResult, UnresolvedField
from src.schemas.tool_result import ThresholdDecision
from src.tools.base import FIELD_TO_TOOL

logger = logging.getLogger(__name__)

_TOOL_TO_FIELDS: dict[str, list[str]] = {}
for _field, _tool in FIELD_TO_TOOL.items():
    _TOOL_TO_FIELDS.setdefault(_tool, []).append(_field)


def _covered_fields(state: dict[str, Any]) -> set[str]:
    covered: set[str] = set()
    for tool_name, result in state.get("resolved_fields", {}).items():
        covered.update(_TOOL_TO_FIELDS.get(tool_name, []))
        covered.add(result.field_name)
        if isinstance(result.value, dict):
            covered.update(result.value.keys())
    return covered


def _decision_from(
    results: list[Any], unresolved: list[UnresolvedField], validation_overall: str | None
) -> str:
    if any(result.decision is ThresholdDecision.REJECTED for result in results):
        return "rejected"
    if unresolved:
        return "human_review"
    if any(result.decision is ThresholdDecision.HUMAN_REVIEW for result in results):
        return "human_review"
    if validation_overall == "human_review":
        return "human_review"
    return "completed"


async def final_node(state: dict[str, Any]) -> dict[str, Any]:
    # When the agent loop failed (Groq/auth/infra), the API layer emits the
    # stream_failed final SSE event from the error key — no business decision
    # should be aggregated from an empty result set.
    if state.get("error"):
        logger.warning("final_node skipped aggregation — agent loop failed: %s", state["error"])
        return {"result": None}

    # Check if LLM was exhausted after retries (infrastructure failure, not business decision)
    if any(state.get("selected_tools", []) == [] and 
           state.get("error") == "agent_llm_unresponsive_after_retries" 
           for _ in [None]):
        logger.error(
            "final_node: LLM unresponsive after %d retries — treating as infrastructure failure (request=%s)",
            3,
            state.get("request_id"),
        )
        return {
            "result": None,
            "error": "agent_llm_unresponsive_after_retries"
        }

    resolved: dict[str, Any] = state.get("resolved_fields", {})
    unresolved_rows: list[dict[str, str]] = list(state.get("unresolved_fields", []))

    # Coverage safety net — any missing field not covered by any tool
    covered = _covered_fields(state)
    safety_net_additions = []
    for field in state["missing_fields"]:
        if field not in covered and not any(
            row.get("field_name") == field for row in unresolved_rows
        ):
            unresolved_rows.append({"field_name": field, "reason": "tool_not_selected"})
            safety_net_additions.append(field)

    if safety_net_additions:
        logger.warning("final_node coverage safety net triggered for: %s", safety_net_additions)

    unresolved_models = [UnresolvedField(**row) for row in unresolved_rows]
    validation = state.get("invoice_validation")

    decision = _decision_from(
        list(resolved.values()), unresolved_models,
        validation.overall_result if validation else None,
    )
    logger.info(
        "final_node: decision=%s resolved=%s unresolved=%s (request=%s)",
        decision,
        list(resolved.keys()),
        [u.field_name for u in unresolved_models],
        state.get("request_id"),
    )

    # Build remarks from tool execution results
    remarks_parts = []
    for tool_name, tool_result in resolved.items():
        if tool_name == "tax_deduction":
            # Extract tax-specific details for remarks
            tool_value = tool_result.value
            if isinstance(tool_value, dict):
                validation_result = tool_value.get("validation_result", "")
                invoice_tax = tool_value.get("invoice_tax_amount")
                expected_tax = tool_value.get("expected_tax")
                variance_percent = tool_value.get("variance_percent")
                reference_rate = tool_value.get("reference_tax_rate")
                rate_source = tool_value.get("reference_tax_rate_source", "unknown")
                
                # Map source to human-readable form
                source_desc = {
                    "settings_default": "default configuration",
                    "available_context_po": "verified PO",
                    "po_lookup": "identified PO",
                }.get(rate_source, rate_source)
                
                if validation_result == "both_computed":
                    remarks_parts.append(f"Tax: Both tax_amount and tax_rate were missing; computed expected tax of {expected_tax:.2f} using reference rate {reference_rate:.0f}% from {source_desc}.")
                elif validation_result == "rate_matched_amount_computed":
                    remarks_parts.append(f"Tax: Extracted tax_rate matched reference rate ({reference_rate:.0f}% from {source_desc}); computed tax_amount as {expected_tax:.2f}.")
                elif validation_result == "zero_tax_valid":
                    remarks_parts.append(f"Tax: Zero-tax scenario validated (expected={expected_tax:.2f}, invoice={invoice_tax:.2f}).")
                elif validation_result == "zero_tax_invalid":
                    remarks_parts.append(f"Tax: Zero-tax scenario with variance outside tolerance (expected={expected_tax:.2f}, invoice={invoice_tax:.2f}, variance={variance_percent:.2f}%).")
                elif validation_result == "rate_mismatch":
                    invoice_rate = tool_value.get("invoice_tax_rate")
                    remarks_parts.append(f"Tax: Invoice tax_rate ({invoice_rate:.0f}%) does not match reference rate ({reference_rate:.0f}% from {source_desc}).")
                elif tool_result.decision is ThresholdDecision.REJECTED:
                    remarks_parts.append(f"Tax: Variance {variance_percent:.2f}% exceeds rejection threshold (expected={expected_tax:.2f}, invoice={invoice_tax:.2f}).")
                elif tool_result.decision is ThresholdDecision.HUMAN_REVIEW:
                    remarks_parts.append(f"Tax: Variance {variance_percent:.2f}% in review band (expected={expected_tax:.2f}, invoice={invoice_tax:.2f}).")
                else:
                    remarks_parts.append(f"Tax: Validated successfully (variance {variance_percent:.2f}%).")
        
        elif tool_name == "po_identification":
            tool_value = tool_result.value
            if isinstance(tool_value, dict):
                po_number = tool_value.get("po_number")
                remarks_parts.append(f"PO: Identified PO {po_number}.")
        
        elif tool_name == "vendor_identification":
            tool_value = tool_result.value
            if isinstance(tool_value, dict):
                vendor_name = tool_value.get("vendor_name")
                remarks_parts.append(f"Vendor: Identified vendor {vendor_name}.")
        
        elif tool_name == "total_amount_deduction":
            tool_value = tool_result.value
            if isinstance(tool_value, dict):
                variance_percent = tool_value.get("variance_percent")
                if tool_result.decision is ThresholdDecision.REJECTED:
                    remarks_parts.append(f"Total Amount: Variance {variance_percent:.2f}% exceeds rejection threshold.")
                elif tool_result.decision is ThresholdDecision.HUMAN_REVIEW:
                    remarks_parts.append(f"Total Amount: Variance {variance_percent:.2f}% in review band.")
                else:
                    remarks_parts.append(f"Total Amount: Validated successfully.")

    final_remarks = " ".join(remarks_parts) if remarks_parts else None

    result = DeductionResult(
        request_id=state["request_id"],
        decision=decision,
        detected_fields={
            tool: DetectedField(value=res.value, confidence=res.confidence)
            for tool, res in resolved.items()
        },
        unresolved_fields=unresolved_models,
        invoice_validation=validation,
        remarks=final_remarks,
    )
    return {"result": result}
