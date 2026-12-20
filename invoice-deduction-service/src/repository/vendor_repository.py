"""Read-only access to vendors.json."""

from __future__ import annotations

import logging

from src.repository import read_json_array
from src.schemas.records import VendorRecord

logger = logging.getLogger(__name__)


def _records(base_dir=None) -> list[VendorRecord]:
    return [VendorRecord(**row) for row in read_json_array("vendors.json", base_dir)]


def get_all_vendors(base_dir=None) -> list[VendorRecord]:
    result = _records(base_dir)
    logger.debug("get_all_vendors: %d records", len(result))
    return result


def get_vendor_by_id(vendor_id: str, base_dir=None) -> VendorRecord | None:
    for vendor in _records(base_dir):
        if vendor.vendor_id == vendor_id:
            logger.debug("get_vendor_by_id(%s): found", vendor_id)
            return vendor
    logger.debug("get_vendor_by_id(%s): not found", vendor_id)
    return None
