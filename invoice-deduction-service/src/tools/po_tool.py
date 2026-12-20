"""PO Identification — cosine ranking, Groq selection, status gate."""

from __future__ import annotations

import json
import logging
from typing import Any

from src.agent.tool_selector import GroqToolSelector
from src.repository import po_repository
from src.schemas.records import POItemRecord, PORecord, VendorRecord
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
from src.utils.similarity import best_similarity

logger = logging.getLogger(__name__)

_TOOL_NAME = "po_identification"
_MAX_CANDIDATES = 5


class POTool(BaseTool):
    name = _TOOL_NAME
    required_fields = ["po_number", "po_id"]
    depends_on = ["vendor_identification"]
    description = (
        "Identify the purchase order matching the invoice. Required when no verified "
        "PO record exists in available_context (a raw po_number alone is not verified "
        "context). Requires: the verified vendor record. Performs cosine-similarity "
        "ranking over the vendor's POs, LLM final selection, and a PO status "
        "eligibility gate. Produces: {po_number, status} written to shared state."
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

    @staticmethod
    def _invoice_item_texts(state: dict[str, Any]) -> list[str]:
        return [
            item.description
            for item in state["extracted_document"].items
            if item.description
        ]

    def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        settings = state["settings"]
        request_id = state["request_id"]
        vendor = self._vendor_record(state)

        if vendor is None:
            logger.warning("po_identification: vendor_record_missing (request=%s)", request_id)
            return {
                "resolved_fields": {},
                "unresolved_fields": [
                    {"field_name": "po_number", "reason": "vendor_record_missing"}
                ]
            }

        invoice_texts = self._invoice_item_texts(state)
        candidates: list[tuple[PORecord, list[POItemRecord], float]] = []
        for po in po_repository.get_pos_by_vendor(vendor.vendor_id):
            items = po_repository.get_po_items_by_po(po.po_id)
            item_texts = [item.item_description or "" for item in items]
            score = (
                max(
                    (best_similarity(text, item_texts) for text in invoice_texts),
                    default=0.0,
                )
                if invoice_texts and item_texts
                else 0.0
            )
            candidates.append((po, items, score))
            logger.debug("PO candidate %s score=%.3f", po.po_number, score)

        if not candidates:
            logger.warning("po_identification: no_po_found for vendor %s", vendor.vendor_id)
            return {
                "resolved_fields": {},
                "unresolved_fields": [
                    {"field_name": "po_number", "reason": "no_po_found"}
                ]
            }

        candidates.sort(key=lambda entry: entry[2], reverse=True)
        top = candidates[:_MAX_CANDIDATES]

        selector = GroqToolSelector()
        selection = selector.rank_po_candidates(
            [
                {
                    "po_number": po.po_number,
                    "status": po.status,
                    "item_descriptions": [item.item_description for item in items],
                }
                for po, items, _score in top
            ],
            request_id=request_id,
        )

        if selection is None:
            logger.info(
                "po ranking: LLM ranking unparseable — falling back to cosine best "
                "(po=%s cosine=%.3f)", top[0][0].po_number, top[0][2],
            )
            chosen, confidence = top[0][0], top[0][2]
        else:
            po_number = selection.get("po_number")
            llm_confidence = float(selection.get("confidence") or 0.0)
            chosen = next((po for po, _i, _s in top if po.po_number == po_number), None)
            cosine_score = next(
                (score for po, _i, score in top if po.po_number == po_number), 0.0
            )
            if chosen is None:
                logger.warning(
                    "po ranking: LLM-selected po_number=%s not among candidates — "
                    "falling back to cosine best", po_number,
                )
                chosen, confidence = top[0][0], top[0][2]
            else:
                # Trust the LLM score when it returns one; otherwise fall back to
                # the cosine score of the selected candidate instead of defaulting
                # to 0.0 (which would push a correctly identified PO below the
                # rejection threshold purely because a JSON field was missing).
                confidence = llm_confidence if llm_confidence > 0 else cosine_score
                logger.info(
                    "po ranking: llm_confidence=%.3f cosine_score=%.3f → final=%.3f "
                    "(po=%s)", llm_confidence, cosine_score, confidence, chosen.po_number,
                )

        if chosen.status not in settings.po_eligible_statuses:
            logger.warning(
                "po_status_not_billable: %s has status=%s", chosen.po_number, chosen.status
            )
            return {
                "unresolved_fields": [
                    {"field_name": "po_number", "reason": "po_status_not_billable"}
                ],
                "resolved_fields": {
                    _TOOL_NAME: DetectedFieldResult(
                        field_name="po_number",
                        value={"po_number": chosen.po_number, "status": chosen.status},
                        confidence=confidence,
                        decision=ThresholdDecision.REJECTED,
                        reason="po_status_not_billable",
                    )
                },
            }

        decision = decide_confidence(confidence, settings, "po")
        logger.debug("PO decision=%s confidence=%.3f po=%s", decision.value, confidence, chosen.po_number)
        return {
            "resolved_fields": {
                _TOOL_NAME: DetectedFieldResult(
                    field_name="po_number",
                    value={"po_number": chosen.po_number, "status": chosen.status},
                    confidence=confidence,
                    decision=decision,
                )
            },
            "unresolved_fields": (
                [{"field_name": "po_number", "reason": "below_rejection_threshold"}]
                if decision is ThresholdDecision.REJECTED
                else []
            ),
        }


@lc_tool(_TOOL_NAME)
def po_identification() -> dict:
    """Identify the purchase order matching the invoice.

    Required when no verified PO record exists in available_context.
    Requires: the verified vendor record.
    """
    state = current_state()
    context = state.get("available_context")

    if context is not None and context.po_context is not None:
        logger.debug("po_identification skipped — trusted po_context in available_context")
        payload = {
            "tool": _TOOL_NAME,
            "update": {
                "resolved_fields": {
                    _TOOL_NAME: DetectedFieldResult(
                        field_name="po_number",
                        value={
                            "po_number": context.po_context.po_number,
                            "status": context.po_context.status,
                        },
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
    logger.debug(
        "po_identification: about to append payload to sink, resolved_fields=%s (request=%s)",
        list(payload.get("update", {}).get("resolved_fields", {}).keys()),
        state.get("request_id"),
    )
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
