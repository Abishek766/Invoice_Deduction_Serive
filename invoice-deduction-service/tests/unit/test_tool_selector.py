from src.agent.tool_selector import GroqToolSelector, data_block
from src.clients.groq_client import LLMResponse


class _StubClient:
    model = "stub-model"

    def complete(self, messages, tools=None):
        return LLMResponse(content=self.content, input_tokens=10, output_tokens=5)


def test_rank_po_candidates_parses_json(data_root):
    stub = _StubClient()
    stub.content = '{"po_number": "PO-2026-0001", "confidence": 0.9}'
    selector = GroqToolSelector(client=stub)
    parsed = selector.rank_po_candidates([{"po_number": "PO-2026-0001"}], "REQ-9")
    assert parsed == {"po_number": "PO-2026-0001", "confidence": 0.9}


def test_rank_po_candidates_returns_none_on_bad_json(data_root):
    stub = _StubClient()
    stub.content = "not json"
    selector = GroqToolSelector(client=stub)
    assert selector.rank_po_candidates([], "REQ-9") is None


def test_data_block_delimits_untrusted_payload():
    block = data_block({"vendor_name": "ABC"})
    assert block.startswith("<<<INVOICE_DATA")
    assert block.endswith("INVOICE_DATA>>>")
