"""SSE event formatting helpers."""

from __future__ import annotations

import json
from typing import Any


def sse_event(payload: dict[str, Any]) -> str:
    """Format one SSE message: JSON on the ``data:`` field, terminated per spec."""
    return f"data: {json.dumps(payload, default=str)}\n\n"
