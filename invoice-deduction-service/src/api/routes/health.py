"""Health check endpoints.

GET /health        — liveness probe (is the process alive?)
GET /health/ready  — readiness probe (is the service ready to handle requests?)
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel

from src.config.settings import DATA_DIR, get_settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["Health"])

_REQUIRED_DATA_FILES = (
    "vendors.json",
    "purchase_orders.json",
    "purchase_order_items.json",
)


class LivenessResponse(BaseModel):
    status: str
    service: str


class ReadinessResponse(BaseModel):
    status: str
    service: str
    config_loaded: bool
    data_files: dict[str, bool]
    graph_compiled: bool


@router.get(
    "",
    summary="Liveness probe",
    description="Returns 200 when the process is running. Used by container orchestrators to decide whether to restart the container.",
    response_model=LivenessResponse,
)
def liveness() -> LivenessResponse:
    return LivenessResponse(status="ok", service="invoice-deduction-service")


@router.get(
    "/ready",
    summary="Readiness probe",
    description="Returns 200 when the service has loaded configuration, verified data files, and compiled the graph. Returns 503 when any dependency is not ready.",
    response_model=ReadinessResponse,
    responses={503: {"description": "Service not ready"}},
)
def readiness() -> ReadinessResponse:
    from fastapi import HTTPException

    from src.agent.graph import get_graph

    config_loaded = False
    try:
        get_settings()
        config_loaded = True
    except Exception:
        pass

    data_files = {
        name: (Path(DATA_DIR) / name).is_file()
        for name in _REQUIRED_DATA_FILES
    }

    graph_compiled = False
    try:
        graph_compiled = get_graph() is not None
    except Exception:
        pass

    all_ready = config_loaded and all(data_files.values()) and graph_compiled

    response = ReadinessResponse(
        status="ready" if all_ready else "not_ready",
        service="invoice-deduction-service",
        config_loaded=config_loaded,
        data_files=data_files,
        graph_compiled=graph_compiled,
    )

    if not all_ready:
        logger.warning("readiness check failed: %s", response.model_dump())
        raise HTTPException(status_code=503, detail=response.model_dump())

    return response
