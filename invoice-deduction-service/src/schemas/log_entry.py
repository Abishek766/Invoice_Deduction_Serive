"""LLM and error log entry schemas."""

from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel


def _utc_now() -> datetime:
    return datetime.now(tz=timezone.utc)


class LLMLogEntry(BaseModel):
    log_id: str
    request_id: str
    processing_stage: str
    model_name: str
    input_tokens: int | None = None  # None when the call fails before a response
    output_tokens: int | None = None
    processing_time: float
    created_at: datetime


class ErrorLogEntry(BaseModel):
    error_id: str
    request_id: str
    processing_stage: str
    error_type: str
    error_message: str
    created_at: datetime


def new_timestamp() -> datetime:
    return _utc_now()
