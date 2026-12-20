"""External Groq API integration via the REST endpoint — no vendor SDK.

The only transport this service needs besides the autonomous LangChain agent
loop is a single chat completion (PO candidate ranking), which the Groq REST
API serves directly:

    POST https://api.groq.com/openai/v1/chat/completions
    Authorization: Bearer <GROQ_API_KEY>
    {"model": ..., "messages": [...]}

Response fields consumed: ``choices[0].message.content`` and
``usage.prompt_tokens`` / ``usage.completion_tokens``. No deduction-domain
logic lives here; parsing of ranking JSON stays in ``tool_selector.py``.

Implements exponential backoff retry on 429 (rate limit) errors.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable

import httpx

from src.schemas.llm import LLMResponse  # noqa: F401 — re-exported for callers

logger = logging.getLogger(__name__)

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_TIMEOUT_SECONDS = float(os.getenv("GROQ_TIMEOUT_SECONDS", "30"))
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")


class GroqAPIError(RuntimeError):
    """Any Groq invocation failure (connectivity, timeout, HTTP error, bad body)."""


class GroqClient:
    """Thin REST wrapper around Groq's OpenAI-compatible chat-completions API."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        transport: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.api_key = api_key or os.getenv("GROQ_API_KEY", "")
        self.model = model or GROQ_MODEL
        self.timeout = timeout if timeout is not None else GROQ_TIMEOUT_SECONDS
        self._transport = transport

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST with retry on 429 (rate limit) errors."""
        if not self.api_key:
            raise GroqAPIError("GROQ_API_KEY is not configured")
        
        max_retries = 3
        base_delay = 0.5  # seconds
        
        for attempt in range(max_retries):
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            }
            try:
                response = httpx.post(
                    GROQ_API_URL, headers=headers, json=payload, timeout=self.timeout
                )
            except httpx.TimeoutException as exc:
                logger.error("Groq request timed out after %ss (model=%s)", self.timeout, self.model)
                raise GroqAPIError(f"Groq request timed out after {self.timeout}s") from exc
            except httpx.HTTPError as exc:
                logger.error("Groq HTTP transport error: %s: %s", type(exc).__name__, exc)
                raise GroqAPIError(f"{type(exc).__name__}: {exc}") from exc

            # Retry on 429 rate limit
            if response.status_code == 429:
                retry_after = response.headers.get("retry-after", str(base_delay * (2 ** attempt)))
                try:
                    wait_seconds = float(retry_after)
                except (ValueError, TypeError):
                    wait_seconds = base_delay * (2 ** attempt)
                
                if attempt < max_retries - 1:
                    logger.warning(
                        "Groq rate limited (429); retrying in %.1fs (attempt %d/%d)",
                        wait_seconds,
                        attempt + 1,
                        max_retries,
                    )
                    time.sleep(wait_seconds)
                    continue
                else:
                    logger.error("Groq rate limited (429) after %d retries", max_retries)
                    raise GroqAPIError(
                        f"Groq API rate limited after {max_retries} retries: {response.text[:300]}"
                    )

            # Other 4xx/5xx errors
            if response.status_code >= 400:
                logger.error("Groq API returned HTTP %s: %s", response.status_code, response.text[:200])
                raise GroqAPIError(
                    f"Groq API returned HTTP {response.status_code}: {response.text[:300]}"
                )
            
            # Success
            try:
                return response.json()
            except ValueError as exc:
                logger.error("Groq API returned a non-JSON body")
                raise GroqAPIError(f"Groq API returned a non-JSON body: {exc}") from exc
        
        # Shouldn't reach here, but fail safely
        raise GroqAPIError("Groq request failed after all retries")

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """One chat completion; returns message content and token usage."""
        payload: dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            payload["tools"] = tools

        logger.debug("Groq completion request (model=%s, messages=%d)", self.model, len(messages))

        if self._transport is not None:
            body = self._transport(payload)
        else:
            body = self._post(payload)

        choices = body.get("choices") or []
        message = (choices[0] or {}).get("message", {}) if choices else {}
        content = message.get("content")
        usage = body.get("usage") or {}
        input_tokens = usage.get("prompt_tokens")
        output_tokens = usage.get("completion_tokens")

        if not isinstance(content, str) and content is not None:
            content = str(content)

        result = LLMResponse(
            content=content,
            input_tokens=input_tokens if isinstance(input_tokens, int) else None,
            output_tokens=output_tokens if isinstance(output_tokens, int) else None,
        )
        logger.debug(
            "Groq completion done (in=%s, out=%s tokens)", result.input_tokens, result.output_tokens
        )
        return result
