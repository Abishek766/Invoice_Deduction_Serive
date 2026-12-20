"""Agent node — runs the autonomous tool-calling loop and merges its results.

The detection tools are @tool-decorated functions in their own modules
(``src/tools/*``) and are handed to the prebuilt agent as ``tools=[...]``
objects; the framework executes whichever the LLM triggers and loops until the
final answer. This node sets the request-scoped context the decorated tools
read (state + result sink), invokes the loop once, and folds the executed
tools' partial-state payloads into DeductionState. Implements retry logic for
empty LLM responses (e.g., after rate limit recovery).
"""

from __future__ import annotations

import logging
import time
from typing import Any

from src.agent.tool_selector import build_agent, data_block
from src.clients.groq_client import GroqAPIError
from src.tools.base import get_langchain_tools, reset_request_context, set_request_context

logger = logging.getLogger(__name__)


def execute_agent(state: dict[str, Any]) -> dict[str, Any]:
    """Run the autonomous agent loop with retry on empty responses.
    
    Retries up to 3 times with exponential backoff if the LLM returns
    an empty tool_calls list (can happen after rate limit recovery).
    """
    max_retries = 3
    base_delay = 1.0  # seconds
    
    for attempt in range(max_retries):
        sink: list[dict[str, Any]] = []
        agent = build_agent(get_langchain_tools())
        set_request_context(state, sink)
        try:
            # Extract context for logging (handle Pydantic models)
            vendor_id = None
            po_number = None
            available_context = state.get("available_context")
            if available_context:
                if hasattr(available_context, "vendor") and available_context.vendor:
                    vendor_id = available_context.vendor.vendor_id
                if hasattr(available_context, "po_context") and available_context.po_context:
                    po_number = available_context.po_context.po_number
            
            logger.debug(
                "agent_node attempt %d: invoking LLM with missing_fields=%s vendor=%s po=%s (request=%s)",
                attempt + 1,
                state["missing_fields"],
                vendor_id,
                po_number,
                state.get("request_id"),
            )
            agent.invoke(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": data_block(
                                {
                                    "missing_fields": state["missing_fields"],
                                    "extracted_document": state[
                                        "extracted_document"
                                    ].model_dump(mode="json"),
                                    "available_context": (
                                        state["available_context"].model_dump(mode="json")
                                        if state.get("available_context")
                                        else None
                                    ),
                                }
                            ),
                        }
                    ]
                }
            )
        finally:
            reset_request_context()

        resolved: dict[str, Any] = {}
        unresolved: list[dict[str, str]] = []
        executed: list[str] = []
        invoice_validation = None
        for i, payload in enumerate(sink):
            logger.debug(
                "processing sink payload %d: tool=%s, keys=%s (request=%s)",
                i,
                payload.get("tool"),
                list(payload.keys()),
                state.get("request_id"),
            )
            executed.append(payload["tool"])
            update = payload["update"]
            logger.debug(
                "sink payload %d update keys: %s (request=%s)",
                i,
                list(update.keys()),
                state.get("request_id"),
            )
            resolved_from_update = update.get("resolved_fields", {})
            logger.debug(
                "payload tool=%s has resolved_fields: %s (request=%s)",
                payload["tool"],
                list(resolved_from_update.keys()),
                state.get("request_id"),
            )
            resolved.update(resolved_from_update)
            unresolved.extend(update.get("unresolved_fields", []))
            if update.get("invoice_validation") is not None:
                invoice_validation = update["invoice_validation"]

        logger.debug(
            "execute_agent: sink has %d payloads, executed=%s, resolved_tools=%s (request=%s)",
            len(sink),
            executed,
            list(resolved.keys()),
            state.get("request_id"),
        )

        # Success: LLM generated tool calls or was expected to do so
        if executed or not state["missing_fields"]:
            logger.debug(
                "agent_node attempt %d: LLM execution successful with %d tools (request=%s)",
                attempt + 1,
                len(executed),
                state.get("request_id"),
            )
            merged: dict[str, Any] = {"selected_tools": executed, "resolved_fields": resolved}
            if unresolved:
                merged["unresolved_fields"] = unresolved
            if invoice_validation is not None:
                merged["invoice_validation"] = invoice_validation
            return merged
        
        # Empty response on a request that requires tool calls — retry
        if attempt < max_retries - 1:
            delay = base_delay * (2 ** attempt)  # exponential backoff
            logger.warning(
                "agent_node attempt %d/%d returned no tools for missing_fields=%s; "
                "retrying in %.1fs (request=%s)",
                attempt + 1,
                max_retries,
                state["missing_fields"],
                delay,
                state.get("request_id"),
            )
            time.sleep(delay)
        else:
            logger.error(
                "agent_node exhausted %d retries with no tools for missing_fields=%s (request=%s)",
                max_retries,
                state["missing_fields"],
                state.get("request_id"),
            )
            # Exhausted retries = LLM infrastructure failure, not a business decision
            return {
                "selected_tools": [],
                "error": "agent_llm_unresponsive_after_retries"
            }


async def agent_node(state: dict[str, Any]) -> dict[str, Any]:
    try:
        merged = execute_agent(state)
    except GroqAPIError as exc:
        # All Groq calls happen after the stream opened — surfaced via stream_failed.
        logger.error("autonomous agent Groq failure: %s", exc)
        return {"selected_tools": [], "error": "groq_selection_failed"}
    except Exception as exc:  # noqa: BLE001 — loop infrastructure failure
        logger.exception("autonomous agent loop failed")
        return {"selected_tools": [], "error": f"agent_loop_failed: {type(exc).__name__}"}
    return merged
