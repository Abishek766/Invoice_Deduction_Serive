"""DeductionState — the shared LangGraph pipeline state DTO."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from src.config.settings import ThresholdConfig
from src.schemas.request import AvailableContext, ExtractedDocument
from src.schemas.response import DeductionResult, InvoiceValidationResult
from src.schemas.tool_result import DetectedFieldResult


def merge_resolved_fields(existing: dict, incoming: dict) -> dict:
    """Dict-merge reducer — parallel Stage 3 Send nodes update disjoint keys."""
    return {**existing, **incoming}


def merge_unresolved_fields(existing: list, incoming: list) -> list:
    """Append reducer, order-preserving and duplicate-safe.

    Tools propagate their unresolved rows into the live state mid-loop AND
    agent_node returns the merged sink rows post-loop; without de-duplication
    the same (field_name, reason) pair would appear twice in the final result.
    """
    merged = list(existing)
    seen = {(row.get("field_name"), row.get("reason")) for row in merged}
    for row in incoming:
        key = (row.get("field_name"), row.get("reason"))
        if key not in seen:
            merged.append(row)
            seen.add(key)
    return merged


class DeductionState(TypedDict, total=False):
    # Input (set once at start) — available_context is trusted pre-verified input
    request_id: str
    missing_fields: list[str]
    extracted_document: ExtractedDocument
    available_context: AvailableContext | None
    settings: ThresholdConfig
    sse_queue: Any

    # Set by agent_node
    selected_tools: list[str]

    # Set by dependency_node
    execution_plan: list[str]

    # Written by tool nodes as they complete (reduced — parallel-safe)
    resolved_fields: Annotated[dict[str, DetectedFieldResult], merge_resolved_fields]
    unresolved_fields: Annotated[list[dict[str, str]], merge_unresolved_fields]

    # Written by the Invoice Validation node
    invoice_validation: InvoiceValidationResult | None

    # Written by final_node
    result: DeductionResult | None
    error: str | None
