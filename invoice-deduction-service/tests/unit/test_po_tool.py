from src.schemas.records import VendorRecord
from src.schemas.request import ExtractedDocument, ExtractedItem
from src.schemas.tool_result import DetectedFieldResult, ThresholdDecision
from src.tools.po_tool import POTool


def _state(config, vendor: VendorRecord, extracted: ExtractedDocument):
    return {
        "request_id": "REQ-1",
        "settings": config,
        "extracted_document": extracted,
        "available_context": None,
        "resolved_fields": {
            "vendor_identification": DetectedFieldResult(
                field_name="vendor_name",
                value=vendor.model_dump(),
                confidence=1.0,
                decision=ThresholdDecision.ACCEPTED,
            )
        },
    }


def test_similarity_selection_with_status_gate_pass(threshold_config, data_root, monkeypatch):
    monkeypatch.setattr(
        "src.tools.po_tool.GroqToolSelector",
        type("S", (), {"rank_po_candidates": lambda self, candidates, request_id="": None}),
    )
    vendor = VendorRecord(vendor_id="V001", vendor_name="ABC Technologies Pvt Ltd")
    extracted = ExtractedDocument(
        items=[ExtractedItem(description="Laptop, 16GB RAM, 512GB SSD", quantity=1)]
    )
    update = POTool().execute(_state(threshold_config, vendor, extracted))
    result = update["resolved_fields"]["po_identification"]
    assert result.value == {"po_number": "PO-2026-0001", "status": "processing"}
    assert result.decision is ThresholdDecision.ACCEPTED


def test_non_billable_status_is_rejected(threshold_config, data_root, monkeypatch):
    monkeypatch.setattr(
        "src.tools.po_tool.GroqToolSelector",
        type("S", (), {"rank_po_candidates": lambda self, candidates, request_id="": None}),
    )
    vendor = VendorRecord(vendor_id="V002", vendor_name="Global Office Supplies")
    extracted = ExtractedDocument(
        items=[ExtractedItem(description="A4 paper ream", quantity=10)]
    )
    update = POTool().execute(_state(threshold_config, vendor, extracted))
    assert update["unresolved_fields"][0]["reason"] == "po_status_not_billable"
    assert (
        update["resolved_fields"]["po_identification"].decision
        is ThresholdDecision.REJECTED
    )


def test_missing_vendor_record_is_unresolved(threshold_config, data_root):
    vendor = None
    extracted = ExtractedDocument(items=[])
    state = _state(threshold_config, vendor, extracted)
    state["resolved_fields"] = {}
    update = POTool().execute(state)
    assert update["unresolved_fields"][0]["reason"] == "vendor_record_missing"
