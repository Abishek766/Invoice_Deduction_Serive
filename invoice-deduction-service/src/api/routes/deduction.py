"""POST /Deduction — SSE endpoint; the API layer owns the single final SSE event."""

from __future__ import annotations

import asyncio
import logging
from typing import AsyncIterator

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from src.agent.graph import get_graph
from src.config.settings import ThresholdConfig, get_settings
from src.schemas.request import DeductionRequest
from src.schemas.response import DeductionResult
from src.utils.sse import sse_event

logger = logging.getLogger(__name__)

router = APIRouter()

_SENTINEL = object()


async def _run_graph(state: dict, queue: asyncio.Queue) -> dict:
    try:
        return await get_graph().ainvoke(state, config={"configurable": {}})
    except Exception as exc:  # noqa: BLE001 — post-open failures become stream_failed
        logger.exception("graph execution failed")
        state["error"] = f"graph_execution_failed: {type(exc).__name__}"
        return state
    finally:
        queue.put_nowait(_SENTINEL)


def _final_event(state: dict) -> dict:
    result: DeductionResult | None = state.get("result")
    
    # Infrastructure failure — LLM unresponsive after retries
    if state.get("error") == "agent_llm_unresponsive_after_retries":
        return {
            "event": "final",
            "stream_status": "stream_failed",
            "decision": None,
            "error": "LLM service unavailable after retries; please try again later",
        }
    
    if state.get("error") or result is None:
        return {
            "event": "final",
            "stream_status": "stream_failed",
            "decision": None,
            "error": state.get("error", "graph_execution_failed"),
        }
    return {
        "event": "final",
        "stream_status": "stream_completed",
        "decision": result.decision,
        "result": result.model_dump(mode="json"),
    }


async def _event_stream(
    request: DeductionRequest, settings: ThresholdConfig
) -> AsyncIterator[str]:
    queue: asyncio.Queue = asyncio.Queue()
    state: dict = {
        "request_id": request.request_id,
        "missing_fields": request.missing_fields,
        "extracted_document": request.extracted_document,
        "available_context": request.available_context,
        "settings": settings,
        "sse_queue": queue,
        "selected_tools": [],
        "execution_plan": [],
        "resolved_fields": {},
        "unresolved_fields": [],
    }
    task = asyncio.create_task(_run_graph(dict(state), queue))
    while True:
        item = await queue.get()
        if item is _SENTINEL:
            break
        yield item
    final_state = await task
    yield sse_event(_final_event(final_state))


@router.post("/Deduction")
async def deduction_endpoint(
    request: DeductionRequest,
    settings: ThresholdConfig = Depends(get_settings),
) -> StreamingResponse:
    """Run the LangGraph deduction workflow and stream SSE events.

    HTTP 200 once the stream opens; business outcomes travel in the final SSE
    event. HTTP 400 is only produced pre-stream by request validation.
    """
    return StreamingResponse(
        _event_stream(request, settings),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
