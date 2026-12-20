"""Threshold configuration loading."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError, model_validator

logger = logging.getLogger(__name__)


class ConfigurationError(RuntimeError):
    """Raised when the threshold configuration is absent, malformed, or invalid."""


class ThresholdConfig(BaseModel):
    """All configurable thresholds, rates, and lists consumed by the service."""

    vendor_identification_acceptance_threshold: float = Field(..., gt=0, le=1)
    vendor_identification_rejection_threshold: float = Field(..., gt=0, le=1)
    po_identification_acceptance_threshold: float = Field(..., gt=0, le=1)
    po_identification_rejection_threshold: float = Field(..., gt=0, le=1)
    variance_acceptance_threshold: float = Field(..., ge=0)
    variance_rejection_threshold: float = Field(..., ge=0)
    reference_tax_rate: float = Field(0.18, ge=0, le=1)
    po_eligible_statuses: list[str] = Field(
        default_factory=lambda: ["processing", "partially_completed"]
    )
    allowed_vendors: list[str] = Field(..., min_length=1)

    @model_validator(mode="after")
    def acceptance_must_exceed_rejection(self) -> "ThresholdConfig":
        if (
            self.vendor_identification_acceptance_threshold
            <= self.vendor_identification_rejection_threshold
        ):
            raise ValueError(
                "vendor_identification_acceptance_threshold must be > rejection threshold"
            )
        if (
            self.po_identification_acceptance_threshold
            <= self.po_identification_rejection_threshold
        ):
            raise ValueError(
                "po_identification_acceptance_threshold must be > rejection threshold"
            )
        if self.variance_rejection_threshold <= self.variance_acceptance_threshold:
            raise ValueError(
                "variance_rejection_threshold must be > variance_acceptance_threshold"
            )
        return self


CONFIG_FILE = Path(os.getenv("CONFIG_PATH", "config/thresholds.json"))
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))

BUSINESS_DATA_FILES = (
    "vendors.json",
    "purchase_orders.json",
    "purchase_order_items.json",
)

_settings_singleton: ThresholdConfig | None = None


def load_settings(config_path: str | Path | None = None) -> ThresholdConfig:
    """Read, parse, and validate the threshold JSON file."""
    path = Path(config_path) if config_path else CONFIG_FILE
    if not path.is_file():
        raise ConfigurationError(f"threshold configuration file not found: {path}")
    try:
        raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigurationError(f"malformed threshold configuration JSON: {exc}") from exc
    try:
        cfg = ThresholdConfig(**raw)
    except ValidationError as exc:
        raise ConfigurationError(f"invalid threshold configuration: {exc}") from exc
    logger.info("configuration loaded from %s", path)
    return cfg


def ensure_business_data_files(data_dir: Path | None = None) -> None:
    """Fail startup when any required business data file is absent."""
    base = Path(data_dir) if data_dir else DATA_DIR
    missing = [name for name in BUSINESS_DATA_FILES if not (base / name).is_file()]
    if missing:
        raise ConfigurationError(
            f"required data file(s) missing in {base}: {', '.join(missing)}"
        )
    logger.info("all business data files present in %s", base)


def set_settings(settings: ThresholdConfig) -> None:
    global _settings_singleton
    _settings_singleton = settings


def get_settings() -> ThresholdConfig:
    if _settings_singleton is None:
        raise ConfigurationError("settings not loaded; application startup did not run")
    return _settings_singleton
