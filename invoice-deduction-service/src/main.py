"""FastAPI application factory and lifespan."""

from __future__ import annotations

from dotenv import load_dotenv

load_dotenv()  # load .env from the service root before any module reads env vars

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from src.agent.graph import build_graph
from src.api.routes.deduction import router as deduction_router
from src.api.routes.health import router as health_router
from src.config.settings import (
    ConfigurationError,
    ensure_business_data_files,
    load_settings,
    set_settings,
)
from src.schemas.response import ErrorResponse

# Configure logging - console + file (DEBUG level for detailed info)
logging_format = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'

# File handler with UTF-8 encoding
file_handler = logging.FileHandler('logs/deduction_service.log', encoding='utf-8')
file_handler.setFormatter(logging.Formatter(logging_format))

# Console handler with errors='replace' to handle Windows cp1252 encoding issues
console_handler = logging.StreamHandler()
console_handler.setFormatter(logging.Formatter(logging_format))

logging.basicConfig(
    level=logging.DEBUG,
    handlers=[console_handler, file_handler]
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    ensure_business_data_files()
    set_settings(settings)
    build_graph()
    logger.info("deduction service started")
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="Invoice Deduction Service",
        description=(
            "Service 2: LLM-selected, LangGraph-orchestrated invoice field "
            "deduction with SSE progress streaming."
        ),
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(deduction_router)
    app.include_router(health_router)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content=ErrorResponse(
                error="Bad Request", message=str(exc.errors()[:5])
            ).model_dump(mode="json"),
        )

    @app.exception_handler(ConfigurationError)
    async def configuration_handler(_: Request, exc: ConfigurationError) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content=ErrorResponse(error="Internal Server Error", message=str(exc)).model_dump(
                mode="json"
            ),
        )

    return app


app = create_app()
