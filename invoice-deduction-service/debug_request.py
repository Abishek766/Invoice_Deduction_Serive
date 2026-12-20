#!/usr/bin/env python3
"""Debug request to test po_identification tool result collection."""

import httpx
import json
import asyncio

async def main():
    payload = {
        "request_id": "REQ-2026-DEBUG",
        "missing_fields": ["po_number"],
        "extracted_document": {
            "invoice_number": "INV-999",
            "invoice_date": "2026-01-20",
            "items": [
                {
                    "description": "Web Design Services",
                    "quantity": 1,
                    "unit_price": 85.0,
                    "line_total": 85.0,
                }
            ],
            "subtotal": 85.0,
        },
        "available_context": {
            "vendor": {
                "vendor_id": "V003",
                "vendor_name": "DEMO - Sliced Invoices",
                "gst_number": "27AABCT1234A1Z5",
                "contact_details": {"email": "test@slicedinvoices.com"},
                "approval_status": "approved",
                "authorized_representatives": [],
            }
        },
    }
    
    async with httpx.AsyncClient() as client:
        async with client.stream("POST", "http://localhost:8000/Deduction", json=payload) as response:
            print(f"Status: {response.status_code}")
            async for line in response.aiter_lines():
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    print(json.dumps(event, indent=2))

if __name__ == "__main__":
    asyncio.run(main())
