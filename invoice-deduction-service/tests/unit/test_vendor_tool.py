from src.schemas.request import ExtractedDocument
from src.schemas.tool_result import ThresholdDecision
from src.tools.vendor_tool import VendorTool


def _state(config, extracted):
    return {
        "request_id": "REQ-1",
        "settings": config,
        "extracted_document": extracted,
        "resolved_fields": {},
        "available_context": None,
    }


def test_exact_gst_match_is_accepted(threshold_config, data_root):
    extracted = ExtractedDocument(gst_number="27AABCT1234A1Z5")
    update = VendorTool().execute(_state(threshold_config, extracted))
    result = update["resolved_fields"]["vendor_identification"]
    assert result.decision is ThresholdDecision.ACCEPTED
    assert result.confidence == 1.0
    assert result.value["vendor_id"] == "V001"
    assert result.value["authorized_representatives"]


def test_no_matching_record_is_rejected(threshold_config, data_root):
    extracted = ExtractedDocument(vendor_name="Unknown Corp", vendor_email="no@where.io")
    update = VendorTool().execute(_state(threshold_config, extracted))
    assert update["resolved_fields"]["vendor_identification"].decision is ThresholdDecision.REJECTED
    assert update["unresolved_fields"][0]["reason"] == "vendor_not_found"


def test_fuzzy_name_match_lands_in_bands(threshold_config, data_root):
    extracted = ExtractedDocument(vendor_name="ABC Technologies")
    update = VendorTool().execute(_state(threshold_config, extracted))
    result = update["resolved_fields"]["vendor_identification"]
    assert result.value["vendor_id"] == "V001"
    assert result.decision in (
        ThresholdDecision.ACCEPTED,
        ThresholdDecision.HUMAN_REVIEW,
    )
