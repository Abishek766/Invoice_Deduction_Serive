"""Repository layer — read-only JSON access to business data, append-only logs."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from src.config import settings

logger = logging.getLogger(__name__)


def _data_dir() -> Path:
    return Path(settings.DATA_DIR)


def read_json_array(filename: str, base_dir: Path | None = None) -> list[dict[str, Any]]:
    path = (Path(base_dir) if base_dir else _data_dir()) / filename
    if not path.is_file():
        logger.warning("data file not found, returning empty list: %s", path)
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def write_json_array(
    filename: str, payload: list[dict[str, Any]], base_dir: Path | None = None
) -> None:
    """Atomic read-modify-write: rewrite the full array file via a temp file."""
    base = Path(base_dir) if base_dir else _data_dir()
    base.mkdir(parents=True, exist_ok=True)
    path = base / filename
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.error("failed to write %s: %s", path, exc)
        raise
