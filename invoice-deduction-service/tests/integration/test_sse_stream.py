import json


def _stream_with_agent(client, monkeypatch, threshold_config, payload, executed):
    from src.agent.nodes import agent_node as agent_node_module
    from src.tools.base import execute_tool_payload

    def fake_execute_agent(state):
        resolved, unresolved, validation = {}, [], None
        for name in executed:
            update = execute_tool_payload(name, state)["update"]
            resolved.update(update.get("resolved_fields", {}))
            unresolved.extend(update.get("unresolved_fields", []))
            if update.get("invoice_validation") is not None:
                validation = update["invoice_validation"]
        merged = {"selected_tools": list(executed), "resolved_fields": resolved}
        if unresolved:
            merged["unresolved_fields"] = unresolved
        if validation is not None:
            merged["invoice_validation"] = validation
        return merged

    monkeypatch.setattr(agent_node_module, "execute_agent", fake_execute_agent)
    with client.stream("POST", "/Deduction", json=payload) as response:
        assert response.status_code == 200
        lines = [line for line in response.iter_lines() if line.startswith("data: ")]
    return [json.loads(line[len("data: "):]) for line in lines]


def test_no_events_for_unexecuted_tools(app_client, monkeypatch, threshold_config, data_root):
    payload = {
        "request_id": "REQ-SSE-1",
        "missing_fields": ["invoice_number"],
        "extracted_document": {"invoice_number": None, "invoice_date": "2026-01-01"},
        "available_context": {
            "vendor": {
                "vendor_id": "V001",
                "vendor_name": "ABC Technologies Pvt Ltd",
                "authorized_representatives": ["Rajesh Kumar"],
            }
        },
    }
    payloads = _stream_with_agent(
        app_client, monkeypatch, threshold_config, payload, ["invoice_validation"]
    )
    tools = {
        p["tool"] for p in payloads if p.get("event") in ("tool_started", "tool_completed")
    }
    assert tools == {"invoice_validation"}


def test_unselected_field_surfaces_as_tool_not_selected(
    app_client, monkeypatch, threshold_config, data_root
):
    payload = {
        "request_id": "REQ-SSE-2",
        "missing_fields": ["signature", "some_unknown_field"],
        "extracted_document": {"signature": "Rajesh Kumar"},
        "available_context": {
            "vendor": {
                "vendor_id": "V001",
                "vendor_name": "ABC Technologies Pvt Ltd",
                "authorized_representatives": ["Rajesh Kumar"],
            }
        },
    }
    payloads = _stream_with_agent(
        app_client, monkeypatch, threshold_config, payload, ["invoice_validation"]
    )
    final = payloads[-1]
    reasons = {u["field_name"]: u["reason"] for u in final["result"]["unresolved_fields"]}
    assert reasons["some_unknown_field"] == "no_tool_available"
