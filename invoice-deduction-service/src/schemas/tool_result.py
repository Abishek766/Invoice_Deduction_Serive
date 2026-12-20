"""Internal schemas produced by detection tools."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ThresholdDecision(str, Enum):
    ACCEPTED = "accepted"
    HUMAN_REVIEW = "human_review"
    REJECTED = "rejected"
    UNRESOLVED = "unresolved"


class DetectedFieldResult(BaseModel):
    field_name: str
    value: Any
    confidence: float = Field(..., ge=0.0, le=1.0)
    decision: ThresholdDecision
    reason: str | None = None


class ToolResult(BaseModel):
    tool_name: str
    success: bool
    detected_fields: list[DetectedFieldResult] = Field(default_factory=list)
    error_message: str | None = None
