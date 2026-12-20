"""Tool registry, base class, threshold decisions, and the node runner.

The registry metadata here is the single source of truth for the tool
definitions serialised to Groq and for validating LLM-returned tool names.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Callable

from src.repository import log_repository
from src.repository.log_repository import new_error_id
from src.schemas.log_entry import ErrorLogEntry, new_timestamp
from src.schemas.tool_result import ThresholdDecision
from src.utils.sse import sse_event

if TYPE_CHECKING:
    from src.agent.state import DeductionState
    from src.config.settings import ThresholdConfig

logger = logging.getLogger(__name__)

# --- request-scoped context for the autonomous agent loop ---------------------
# LangChain tool functions receive their arguments from the LLM; the request
# state (settings, extracted document, SSE queue) must therefore travel out of
# band. agent_node sets these before invoking the agent and resets them after.

_state_ctx: ContextVar[Any] = ContextVar("deduction_state")
_sink_ctx: ContextVar[Any] = ContextVar("deduction_sink")


def set_request_context(state: dict[str, Any], sink: list[dict[str, Any]]) -> None:
    _state_ctx.set(state)
    _sink_ctx.set(sink)


def reset_request_context() -> None:
    _state_ctx.set(None)
    _sink_ctx.set(None)


def current_state() -> dict[str, Any]:
    state = _state_ctx.get(None)
    if state is None:
        raise RuntimeError("request state context is not set")
    return state


def current_sink() -> list[dict[str, Any]]:
    sink = _sink_ctx.get(None)
    if sink is None:
        raise RuntimeError("request sink context is not set")
    return sink


# --- LangChain tool registry ---------------------------------------------------
# Each tool module decorates its own function with @lc_tool("<name>"); the
# decorator registers the resulting tool object here so the autonomous agent
# receives exactly the registered business tools.

LANGCHAIN_TOOLS: dict[str, Callable[..., Any]] = {}


def lc_tool(name: str):
    """Decorator factory registering a @tool-decorated detection workflow.

    Applies ``langchain_core.tools.tool`` when available; otherwise returns the
    plain function so the modules stay importable in SDK-free environments
    (unit tests that never run the agent loop).
    """
    try:
        from langchain_core.tools import tool as _langchain_tool

        def _decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
            wrapped = _langchain_tool(name)(fn)
            LANGCHAIN_TOOLS[name] = wrapped
            return wrapped

    except ImportError:  # pragma: no cover - dependency guard

        def _decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
            LANGCHAIN_TOOLS[name] = fn
            return fn

    return _decorate


def get_langchain_tools() -> list[Callable[..., Any]]:
    return list(LANGCHAIN_TOOLS.values())


class BaseTool(ABC):
    """Contract every detection tool fulfils; autonomous execution is handled
    by the @lc_tool-decorated function in each tool module."""

    name: str
    required_fields: list[str]
    depends_on: list[str]
    description: str

    @abstractmethod
    def execute(self, state: "DeductionState") -> dict[str, Any]:
        """Return a partial DeductionState update (LangGraph merges via reducers)."""


TOOL_REGISTRY: dict[str, BaseTool] = {}  # populated by _register below


def _register(tool: BaseTool) -> BaseTool:
    TOOL_REGISTRY[tool.name] = tool
    return tool


def tool_definitions() -> list[dict[str, Any]]:
    """Serialise the registry into OpenAI-compatible tool definitions for Groq."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": {"type": "object", "properties": {}},
            },
        }
        for tool in TOOL_REGISTRY.values()
    ]


def decide_confidence(
    score: float, settings: "ThresholdConfig", kind: str
) -> ThresholdDecision:
    """Three-band identification decision shared by Vendor and PO tools."""
    acceptance = getattr(settings, f"{kind}_identification_acceptance_threshold")
    rejection = getattr(settings, f"{kind}_identification_rejection_threshold")
    if score >= acceptance:
        return ThresholdDecision.ACCEPTED
    if score < rejection:
        return ThresholdDecision.REJECTED
    return ThresholdDecision.HUMAN_REVIEW


def decide_variance(variance: float, settings: "ThresholdConfig") -> ThresholdDecision:
    """Three-band variance decision shared by Tax and Total tools."""
    if variance <= settings.variance_acceptance_threshold:
        return ThresholdDecision.ACCEPTED
    if variance > settings.variance_rejection_threshold:
        return ThresholdDecision.REJECTED
    return ThresholdDecision.HUMAN_REVIEW


def _emit(state: dict[str, Any], payload: dict[str, Any]) -> None:
    queue = state.get("sse_queue")
    if queue is not None:
        queue.put_nowait(sse_event(payload))


def _log_error(request_id: str, stage: str, exc: Exception) -> None:
    log_repository.append_error_log(
        ErrorLogEntry(
            error_id=new_error_id(),
            request_id=request_id,
            processing_stage=stage,
            error_type=type(exc).__name__,
            error_message=str(exc),
            created_at=new_timestamp(),
        )
    )


def execute_tool_payload(tool_name: str, state: "DeductionState") -> dict[str, Any]:
    """Execute one registered tool with SSE + error guarding; return a payload dict."""
    tool = TOOL_REGISTRY[tool_name]
    _emit(state, {"event": "tool_started", "tool": tool_name})
    logger.info(
        "tool %s started (request=%s)", tool_name, state.get("request_id")
    )
    try:
        update = tool.execute(state)
    except Exception as exc:  # noqa: BLE001 — single tool failure is non-fatal
        logger.exception("tool %s failed", tool_name)
        _log_error(state["request_id"], tool_name, exc)
        update = {
            "unresolved_fields": [
                {"field_name": field, "reason": "tool_execution_error"}
                for field in tool.required_fields
            ]
        }
    _emit(state, {"event": "tool_completed", "tool": tool_name})
    logger.info(
        "tool %s completed (request=%s resolved=%s unresolved=%s)",
        tool_name,
        state.get("request_id"),
        list(update.get("resolved_fields", {}).keys()),
        [u.get("field_name") for u in update.get("unresolved_fields", [])],
    )
    return {"tool": tool_name, "update": update}


def propagate_tool_payload(state: dict[str, Any], payload: dict[str, Any]) -> None:
    """Fold one tool's payload into the LIVE state immediately.

    The autonomous agent loop executes several tools within one invocation;
    agent_node only merges the sink after the loop ends. Without this immediate
    propagation, a downstream tool (e.g. po_identification reading the vendor
    record) sees a stale empty resolved_fields and fails with
    vendor_record_missing / po_context_missing. Mutating the shared state dict
    here makes every tool's output visible to the tools the LLM calls next.
    """
    update = payload.get("update", {})
    state.setdefault("resolved_fields", {}).update(update.get("resolved_fields", {}))
    state.setdefault("unresolved_fields", []).extend(update.get("unresolved_fields", []))
    if update.get("invoice_validation") is not None:
        state["invoice_validation"] = update["invoice_validation"]
    logger.debug(
        "propagated tool %s results into live state (request=%s)",
        payload.get("tool"), state.get("request_id"),
    )


FIELD_TO_TOOL: dict[str, str] = {
    "vendor_name": "vendor_identification",
    "vendor_id": "vendor_identification",
    "po_number": "po_identification",
    "po_id": "po_identification",
    "tax_amount": "tax_deduction",
    "tax_rate": "tax_deduction",
    "total_amount": "total_amount_deduction",
    "invoice_number": "invoice_validation",
    "invoice_date": "invoice_validation",
    "signature": "invoice_validation",
}
