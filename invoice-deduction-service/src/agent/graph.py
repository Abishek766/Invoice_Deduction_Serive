"""LangGraph StateGraph — autonomous agent node plus deterministic post-nodes."""

from __future__ import annotations

import logging
from typing import Any

from langgraph.graph import END, START, StateGraph

from src.agent.nodes.agent_node import agent_node
from src.agent.nodes.dependency_node import dependency_node
from src.agent.nodes.final_node import final_node
from src.schemas.state import DeductionState

logger = logging.getLogger(__name__)


def build_graph():
    logger.info("compiling LangGraph deduction graph")
    graph = StateGraph(DeductionState)

    graph.add_node("agent_node", agent_node)
    graph.add_node("dependency_node", dependency_node)
    graph.add_node("final_node", final_node)

    graph.add_edge(START, "agent_node")
    graph.add_edge("agent_node", "dependency_node")
    graph.add_edge("dependency_node", "final_node")
    graph.add_edge("final_node", END)

    compiled = graph.compile()
    logger.info("LangGraph deduction graph compiled successfully")
    return compiled


_compiled: Any = None


def get_graph():
    """Module-level compiled-graph singleton (built once at startup)."""
    global _compiled
    if _compiled is None:
        _compiled = build_graph()
    return _compiled
