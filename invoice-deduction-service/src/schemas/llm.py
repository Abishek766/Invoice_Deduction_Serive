"""LLM response schema — the typed DTO returned by GroqClient.complete()."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class LLMResponse:
    """Structured response from a single Groq chat-completion call."""

    content: str | None = None
    input_tokens: int | None = None   # None when the call fails before a response
    output_tokens: int | None = None  # None when the call fails before a response
