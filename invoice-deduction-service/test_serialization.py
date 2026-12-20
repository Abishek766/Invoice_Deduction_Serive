#!/usr/bin/env python3
"""Test JSON serialization of DetectedFieldResult."""

import json
from src.schemas.tool_result import DetectedFieldResult, ThresholdDecision

# Create a DetectedFieldResult
result = DetectedFieldResult(
    field_name="po_number",
    value={"po_number": "12345", "status": "processing"},
    confidence=0.5,
    decision=ThresholdDecision.REJECTED,
    reason=None,
)

# Test what happens when we serialize with default=str
update = {
    "resolved_fields": {
        "po_identification": result
    }
}

print("Original result:")
print(result)
print("\nResult type:", type(result))
print("\nTrying json.dumps with default=str:")
serialized = json.dumps(update, default=str)
print(serialized)
print("\nAfter json.loads:")
deserialized = json.loads(serialized)
print(deserialized)
print("\nValue of resolved_fields['po_identification']:")
print(deserialized["resolved_fields"]["po_identification"])
print("Type:", type(deserialized["resolved_fields"]["po_identification"]))
