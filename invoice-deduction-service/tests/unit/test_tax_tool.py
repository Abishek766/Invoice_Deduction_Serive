from src.schemas.request import ExtractedDocument, ExtractedItem
from src.schemas.tool_result import DetectedFieldResult, ThresholdDecision
from src.tools.tax_tool import TaxTool


def _state(config, extracted, po_number="PO-2026-0001"):
    resolved = (
        {
            "po_identification": DetectedFieldResult(
                field_name="po_number",
                value={"po_number": po_number, "status": "processing"},
                confidence=1.0,
                decision=ThresholdDecision.ACCEPTED,
            )
        }
        if po_number
        else {}
    )
    return {
        "request_id": "REQ-1",
        "settings": config,
        "extracted_document": extracted,
        "available_context": None,
        "resolved_fields": resolved,
    }


def test_computed_value_when_tax_amount_missing(threshold_config, data_root):
    extracted = ExtractedDocument(
        items=[ExtractedItem(description="Laptop", quantity=2, unit_price=65000.0)]
    )
    update = TaxTool().execute(_state(threshold_config, extracted))
    value = update["resolved_fields"]["tax_deduction"].value
    assert value["taxable_base"] == 130000.0
    assert value["reference_tax_rate"] == 0.18
    assert value["expected_tax"] == 23400.0
    assert value["validation_result"] == "computed"
    assert value["tax_amount"] == 23400.0


def test_variance_decision_when_tax_amount_present(threshold_config, data_root):
    extracted = ExtractedDocument(
        items=[ExtractedItem(description="Laptop", quantity=2, unit_price=65000.0)],
        tax_amount=23500.0,
    )
    update = TaxTool().execute(_state(threshold_config, extracted))
    value = update["resolved_fields"]["tax_deduction"].value
    assert value["variance"] > 0
    assert value["validation_result"] in ("accepted", "human_review", "rejected")


def test_missing_po_context_is_unresolved(threshold_config, data_root):
    extracted = ExtractedDocument(tax_amount=100.0)
    update = TaxTool().execute(_state(threshold_config, extracted, po_number=None))
    assert update["unresolved_fields"][0]["reason"] == "po_context_missing"
