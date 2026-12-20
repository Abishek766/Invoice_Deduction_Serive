"""Agent assembly: autonomous LangChain/LangGraph tool-calling with Groq.

No manual ``.tool_calls`` parsing anywhere: detection workflows are passed to
the prebuilt agent as tool objects (``tools=[...]``), the framework executes
them and loops until the final answer. This module also owns the PO-ranking
single-shot LLM completion and LLM logging.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable

from src.clients.groq_client import GroqAPIError, GroqClient, LLMResponse
from src.prompts.loader import get_prompt_loader
from src.repository import log_repository
from src.repository.log_repository import new_log_id
from src.schemas.log_entry import LLMLogEntry, new_timestamp

logger = logging.getLogger(__name__)


def data_block(payload: dict[str, Any]) -> str:
    """Delimited untrusted-data block — invoice content is never instructions."""
    return "<<<INVOICE_DATA\n" + json.dumps(payload, default=str) + "\nINVOICE_DATA>>>"


def get_chat_model() -> Any:
    """Groq chat model via LangChain (lazy import; bound to tools by the agent).

    The API key is read explicitly from GroqClient (which honours .env via
    load_dotenv in src/main.py) and passed to ChatGroq — the underlying groq
    SDK only reads the process environment at construction time, so an explicit
    key avoids 'api_key client option must be set' failures.
    """
    from langchain_groq import ChatGroq

    client = GroqClient()
    if not client.api_key:
        raise GroqAPIError("GROQ_API_KEY is not configured")
    return ChatGroq(
        model=client.model,
        api_key=client.api_key,
        temperature=0,
        timeout=client.timeout,
    )


def build_agent(tools: list[Callable[..., Any]]):
    """Compile the autonomous agent graph (model ↔ tools loop) with Groq."""
    system_prompt = get_prompt_loader().render("tool_selection")
    try:
        from langchain.agents import create_agent

        return create_agent(
            model=get_chat_model(),
            tools=tools,
            system_prompt=system_prompt or None,
        )
    except ImportError:
        from langgraph.prebuilt import create_react_agent

        return create_react_agent(
            model=get_chat_model(),
            tools=tools,
            prompt=system_prompt or None,
        )


class GroqToolSelector:
    """Owns the single-shot PO-ranking LLM completion and its logging."""

    def __init__(self, client: GroqClient | None = None) -> None:
        self.client = client or GroqClient()
        self.prompts = get_prompt_loader()

    def _log_llm(
        self, request_id: str, stage: str, response: LLMResponse, elapsed: float
    ) -> None:
        log_repository.append_llm_log(
            LLMLogEntry(
                log_id=new_log_id(),
                request_id=request_id,
                processing_stage=stage,
                model_name=self.client.model,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                processing_time=elapsed,
                created_at=new_timestamp(),
            )
        )

    def rank_po_candidates(
        self, candidates: list[dict[str, Any]], request_id: str = ""
    ) -> dict[str, Any] | None:
        """Ask Groq to pick the best PO candidate; returns parsed JSON or None."""
        messages = [
            {"role": "system", "content": self.prompts.render("po_ranking")},
            {"role": "user", "content": data_block({"po_candidates": candidates})},
        ]
        started = time.perf_counter()
        response = self.client.complete(messages)
        self._log_llm(request_id, "po_identification", response, time.perf_counter() - started)
        if not response.content:
            logger.warning("po ranking: empty LLM content — falling back to cosine best")
            return None
        try:
            parsed = json.loads(response.content)
        except (TypeError, ValueError):
            logger.warning(
                "po ranking: unparseable content (%s...) — falling back to cosine best",
                str(response.content)[:200],
            )
            return None
        if not isinstance(parsed, dict):
            logger.warning("po ranking: non-dict JSON payload — falling back")
            return None
        logger.info("po ranking selection payload: %s", parsed)
        return parsed
