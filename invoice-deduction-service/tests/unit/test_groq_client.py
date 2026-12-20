import pytest

from src.clients.groq_client import GroqAPIError, GroqClient, LLMResponse


class _Transport:
    """Captures the request payload; returns a canned REST response body."""

    def __init__(self, body=None, raises=None):
        self.body = body or {
            "choices": [{"message": {"content": '{"po_number": "PO-1"}'}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7},
        }
        self.raises = raises
        self.payload = None

    def __call__(self, payload):
        self.payload = payload
        if self.raises:
            raise self.raises
        return self.body


def test_complete_posts_to_chat_completions_shape():
    transport = _Transport()
    client = GroqClient(api_key="key", model="m1", timeout=1.0, transport=transport)
    response = client.complete([{"role": "user", "content": "hi"}], tools=[{"t": 1}])
    assert isinstance(response, LLMResponse)
    assert response.content == '{"po_number": "PO-1"}'
    assert response.input_tokens == 11
    assert response.output_tokens == 7
    assert transport.payload["model"] == "m1"
    assert transport.payload["messages"] == [{"role": "user", "content": "hi"}]
    assert transport.payload["tools"] == [{"t": 1}]


def test_complete_without_tools_omits_key():
    transport = _Transport()
    client = GroqClient(api_key="key", transport=transport)
    client.complete([{"role": "user", "content": "hi"}])
    assert "tools" not in transport.payload


def test_missing_content_and_usage_are_tolerated():
    transport = _Transport(body={"choices": [], "usage": None})
    client = GroqClient(api_key="key", transport=transport)
    response = client.complete([])
    assert response.content is None
    assert response.input_tokens is None
    assert response.output_tokens is None


def test_transport_timeout_is_wrapped():
    client = GroqClient(api_key="key", transport=_Transport(raises=TimeoutError("t")))
    with pytest.raises(GroqAPIError):
        client.complete([])


def test_missing_api_key_is_rejected_without_network_call():
    client = GroqClient(api_key="")
    with pytest.raises(GroqAPIError):
        client.complete([{"role": "user", "content": "hi"}])
