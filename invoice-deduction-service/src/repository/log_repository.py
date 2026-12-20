"""Append-only LLM and error logs (atomic read-modify-write)."""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

from src.repository import read_json_array, write_json_array

if TYPE_CHECKING:
    from src.schemas.log_entry import ErrorLogEntry, LLMLogEntry

logger = logging.getLogger(__name__)


def _append(filename: str, entry) -> None:
    rows = read_json_array(filename)
    rows.append(entry.model_dump(mode="json"))
    try:
        write_json_array(filename, rows)
    except OSError as exc:
        logger.error("failed to append to %s: %s", filename, exc)
        raise


def append_llm_log(entry: "LLMLogEntry") -> None:
    logger.debug(
        "llm_log: stage=%s model=%s in=%s out=%s tokens",
        entry.processing_stage, entry.model_name,
        entry.input_tokens, entry.output_tokens,
    )
    _append("llm_logs.json", entry)


def append_error_log(entry: "ErrorLogEntry") -> None:
    logger.debug(
        "error_log: stage=%s type=%s",
        entry.processing_stage, entry.error_type,
    )
    _append("error_logs.json", entry)


def new_log_id() -> str:
    return f"LOG-{uuid.uuid4()}"


def new_error_id() -> str:
    return f"ERR-{uuid.uuid4()}"
