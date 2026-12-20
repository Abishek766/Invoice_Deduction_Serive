"""Read-only access to purchase_orders.json and purchase_order_items.json."""

from __future__ import annotations

import logging

from src.repository import read_json_array
from src.schemas.records import POItemRecord, PORecord

logger = logging.getLogger(__name__)


def _po_records(base_dir=None) -> list[PORecord]:
    return [PORecord(**row) for row in read_json_array("purchase_orders.json", base_dir)]


def _item_records(base_dir=None) -> list[POItemRecord]:
    return [
        POItemRecord(**row) for row in read_json_array("purchase_order_items.json", base_dir)
    ]


def get_pos_by_vendor(vendor_id: str, base_dir=None) -> list[PORecord]:
    result = [po for po in _po_records(base_dir) if po.vendor_id == vendor_id]
    logger.debug("get_pos_by_vendor(%s): %d records", vendor_id, len(result))
    return result


def get_po_items_by_po(po_id: str, base_dir=None) -> list[POItemRecord]:
    result = [item for item in _item_records(base_dir) if item.po_id == po_id]
    logger.debug("get_po_items_by_po(%s): %d items", po_id, len(result))
    return result


def get_po_by_id(po_id: str, base_dir=None) -> PORecord | None:
    for po in _po_records(base_dir):
        if po.po_id == po_id:
            logger.debug("get_po_by_id(%s): found", po_id)
            return po
    logger.debug("get_po_by_id(%s): not found", po_id)
    return None


def get_po_by_number(po_number: str, base_dir=None) -> PORecord | None:
    for po in _po_records(base_dir):
        if po.po_number == po_number:
            logger.debug("get_po_by_number(%s): found", po_number)
            return po
    logger.debug("get_po_by_number(%s): not found", po_number)
    return None
