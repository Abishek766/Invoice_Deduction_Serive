"""Shared fixtures: temporary data/config roots, threshold config, app client."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.config import settings as settings_module
from src.config.settings import ThresholdConfig, set_settings

THRESHOLDS = {
    "vendor_identification_acceptance_threshold": 0.85,
    "vendor_identification_rejection_threshold": 0.65,
    "po_identification_acceptance_threshold": 0.85,
    "po_identification_rejection_threshold": 0.65,
    "variance_acceptance_threshold": 0.01,
    "variance_rejection_threshold": 0.03,
    "reference_tax_rate": 0.18,
    "po_eligible_statuses": ["processing", "partially_completed"],
    "allowed_vendors": ["ABC Technologies Pvt Ltd"],
}

VENDORS = [
    {
        "vendor_id": "V001",
        "vendor_name": "ABC Technologies Pvt Ltd",
        "gst_number": "27AABCT1234A1Z5",
        "contact_details": {"email": "accounts@abctech.com", "phone": "+91-9000000001"},
        "approval_status": "approved",
        "authorized_representatives": ["Rajesh Kumar"],
    },
    {
        "vendor_id": "V002",
        "vendor_name": "Global Office Supplies",
        "gst_number": "27AAGOG1234B1Z2",
        "contact_details": {"email": "billing@globaloffice.in"},
        "approval_status": "approved",
        "authorized_representatives": ["Anil Deshmukh"],
    },
]

POS = [
    {
        "po_id": "PO001",
        "vendor_id": "V001",
        "po_number": "PO-2026-0001",
        "po_date": "2026-01-15",
        "status": "processing",
        "total_amount": 150000.0,
        "remaining_balance": 150000.0,
        "tax_rate": 0.18,
    },
    {
        "po_id": "PO003",
        "vendor_id": "V002",
        "po_number": "PO-2026-0003",
        "status": "completed",
        "total_amount": 50000.0,
        "remaining_balance": 0.0,
    },
]

PO_ITEMS = [
    {
        "po_item_id": "POI001",
        "po_id": "PO001",
        "item_description": "Laptop, 16GB RAM, 512GB SSD",
        "quantity": 2,
        "unit_price": 65000.0,
        "amount": 130000.0,
        "invoiced_quantity": 0.0,
    },
    {
        "po_item_id": "POI002",
        "po_id": "PO001",
        "item_description": "Wireless mouse",
        "quantity": 10,
        "unit_price": 1500.0,
        "amount": 15000.0,
        "invoiced_quantity": 0.0,
    },
    {
        "po_item_id": "POI004",
        "po_id": "PO003",
        "item_description": "A4 paper ream",
        "quantity": 100,
        "unit_price": 500.0,
        "invoiced_quantity": 0.0,
    },
]


def write_project(root: Path) -> None:
    config_dir = root / "config"
    data_dir = root / "data"
    config_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "thresholds.json").write_text(json.dumps(THRESHOLDS), encoding="utf-8")
    (data_dir / "vendors.json").write_text(json.dumps(VENDORS), encoding="utf-8")
    (data_dir / "purchase_orders.json").write_text(json.dumps(POS), encoding="utf-8")
    (data_dir / "purchase_order_items.json").write_text(json.dumps(PO_ITEMS), encoding="utf-8")


@pytest.fixture()
def data_root(tmp_path, monkeypatch) -> Path:
    """Point DATA_DIR/CONFIG_FILE at a temporary project tree."""
    write_project(tmp_path)
    monkeypatch.setattr(settings_module, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(settings_module, "CONFIG_FILE", tmp_path / "config" / "thresholds.json")
    return tmp_path


@pytest.fixture()
def threshold_config() -> ThresholdConfig:
    return ThresholdConfig(**THRESHOLDS)


@pytest.fixture()
def app_client(data_root):
    from fastapi.testclient import TestClient

    import src.agent.graph as graph_module
    from src.main import create_app

    set_settings(ThresholdConfig(**THRESHOLDS))
    graph_module._compiled = None  # rebuild against patched selectors per test
    with TestClient(create_app()) as client:
        yield client
    graph_module._compiled = None
