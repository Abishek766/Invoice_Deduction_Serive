import json

PAYLOAD = {
    "request_id": "REQ-2026-0001",
    "missing_fields": ["signature"],
    "extracted_document": {
        "invoice_number": "INV-100",
        "invoice_date": "2026-01-20",
        "signature": "Rajesh Kumar",
    },
    "available_context": {
        "vendor": {
            "vendor_id": "V001",
            "vendor_name": "ABC Technologies Pvt Ltd",
            "gst_number": "27AABCT1234A1Z5",
            "contact_details": {"email": "accounts@abctech.com"},
            "approval_status": "approved",
            "authorized_representatives": ["Rajesh Kumar"],
        }
    },
}


def test_invalid_payload_returns_400_error_shape(app_client):
    response = app_client.post("/Deduction", json={"request_id": ""})
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "Bad Request"
    assert "message" in body


def _install_agent_stub(monkeypatch, executed: list[str]):
    from src.agent.nodes import agent_node as agent_node_module
    from src.tools.base import execute_tool_payload

    def fake_execute_agent(state):
        sink = [
            execute_tool_payload(name, state) for name in executed
        ]
        resolved, unresolved, validation = {}, [], None
        for payload in sink:
            update = payload["update"]
            resolved.update(update.get("resolved_fields", {}))
            unresolved.extend(update.get("unresolved_fields", []))
            if update.get("invoice_validation") is not None:
                validation = update["invoice_validation"]
        merged = {"selected_tools": executed, "resolved_fields": resolved}
        if unresolved:
            merged["unresolved_fields"] = unresolved
        if validation is not None:
            merged["invoice_validation"] = validation
        return merged

    monkeypatch.setattr(agent_node_module, "execute_agent", fake_execute_agent)


def test_sse_stream_completes_with_decision(app_client, monkeypatch, threshold_config, data_root):
    _install_agent_stub(monkeypatch, threshold_config, ["invoice_validation"])
    with app_client.stream("POST", "/Deduction", json=PAYLOAD) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events = [line for line in response.iter_lines() if line.startswith("data: ")]

    payloads = [json.loads(line[len("data: "):]) for line in events]
    tool_events = [p for p in payloads if p.get("event") in ("tool_started", "tool_completed")]
    assert {p["tool"] for p in tool_events} == {"invoice_validation"}

    final = payloads[-1]
    assert final["event"] == "final"
    assert final["stream_status"] == "stream_completed"
    assert final["decision"] == "completed"
    assert final["result"]["request_id"] == "REQ-2026-0001"


def test_sse_stream_failed_on_agent_groq_error(app_client, monkeypatch, threshold_config):
    from src.agent.nodes import agent_node as agent_node_module
    from src.clients.groq_client import GroqAPIError

    def _fail(state):
        raise GroqAPIError("agent loop down")

    monkeypatch.setattr(agent_node_module, "execute_agent", _fail)
    with app_client.stream("POST", "/Deduction", json=PAYLOAD) as response:
        assert response.status_code == 200
        events = [line for line in response.iter_lines() if line.startswith("data: ")]
    final = json.loads(events[-1][len("data: "):])
    assert final["stream_status"] == "stream_failed"
    assert final["decision"] is None
