from src.schemas.request import ExtractedDocument, ExtractedItem
from src.schemas.tool_result import DetectedFieldResult, ThresholdDecision
from src.tools.total_tool import TotalAmountTool


def _state(config, extracted):
    return {
        "request_id": "REQ-1",
        "settings": config,
        "extracted_document": extracted,
        "available_context": None,
        "resolved_fields": {
            "po_identification": DetectedFieldResult(
                field_name="po_number",
                value={"po_number": "PO-2026-0001", "status": "processing"},
                confidence=1.0,
                decision=ThresholdDecision.ACCEPTED,
            )
        },
    }


def test_quantity_matched_computed_total(threshold_config, data_root):
    extracted = ExtractedDocument(
        items=[ExtractedItem(description="Laptop, 16GB RAM, 512GB SSD", quantity=1, unit_price=65000.0)]
    )
    update = TotalAmountTool().execute(_state(threshold_config, extracted))
    value = update["resolved_fields"]["total_amount_deduction"].value
    assert value["po_expected_amount"] == 65000.0
    assert value["invoice_subtotal"] == 65000.0
    assert value["validation_result"] == "computed"
    assert value["total_amount"] == 65000.0


def test_balance_ceiling_unresolved(threshold_config, data_root):
    extracted = ExtractedDocument(
        items=[
            ExtractedItem(description="Laptop, 16GB RAM, 512GB SSD", quantity=2, unit_price=65000.0),
            ExtractedItem(description="Wireless mouse", quantity=10, unit_price=1500.0),
            ExtractedItem(description="Extended warranty plan", quantity=1, unit_price=20000.0),
        ]
    )
    update = TotalAmountTool().execute(_state(threshold_config, extracted))
    assert update["unresolved_fields"][0]["reason"] == "invoice_exceeds_po_balance"


def test_quantity_ceiling_unresolved(threshold_config, data_root):
    extracted = ExtractedDocument(
        items=[ExtractedItem(description="Laptop, 16GB RAM, 512GB SSD", quantity=3, unit_price=65000.0)]
    )
    update = TotalAmountTool().execute(_state(threshold_config, extracted))
    assert (
        update["unresolved_fields"][0]["reason"]
        == "invoice_quantity_exceeds_po_outstanding"
    )
