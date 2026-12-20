"""Dependency node — records executed tools and classifies unsupported fields.

Tool selection and execution both belong to the autonomous agent loop; this
node never selects or adds tools. It bookkeeps the executed plan for
observability and immediately classifies missing fields that no registered
tool can cover.
"""

from __future__ import annotations

import logging
from typing import Any

from src.tools.base import FIELD_TO_TOOL, TOOL_REGISTRY

logger = logging.getLogger(__name__)


async def dependency_node(state: dict[str, Any]) -> dict[str, Any]:
    executed = [name for name in state.get("selected_tools", []) if name in TOOL_REGISTRY]
    logger.debug("dependency_node: executed_tools=%s", executed)

    unresolved = [
        {"field_name": field, "reason": "no_tool_available"}
        for field in state["missing_fields"]
        if FIELD_TO_TOOL.get(field) is None
    ]
    if unresolved:
        logger.warning(
            "dependency_node: unsupported missing fields: %s",
            [u["field_name"] for u in unresolved],
        )

    return {
        "execution_plan": executed,
        "unresolved_fields": unresolved,
        "resolved_fields": {},
    }
