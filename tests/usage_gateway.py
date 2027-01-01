"""In-memory HTTP responses behind the real provider clients."""
import json

import httpx
import pytest

from tests.test_provider_usage import Gateway


def _anthropic(stream: bool) -> httpx.Response:
    usage = {"input_tokens": 8, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2,
             "output_tokens": 2}
    text = {"type": "text", "text": "ok"}
    message = {"id": "x", "type": "message", "role": "assistant", "model": "server",
               "content": [text], "stop_reason": "end_turn", "usage": usage}
    if not stream:
        return httpx.Response(200, json=message)
    chunks: list[dict] = [
        {"type": "message_start", "message": dict(message, content=[], usage=dict(usage, output_tokens=0))},
        {"type": "content_block_start", "index": 0, "content_block": dict(text, text="")},
        {"type": "content_block_delta", "index": 0, "delta": dict(text, type="text_delta")},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": usage},
        {"type": "message_stop"},
    ]
    data = "".join(f"event: {chunk['type']}\ndata: {json.dumps(chunk)}\n\n" for chunk in chunks)
    return httpx.Response(200, content=data, headers={"content-type": "text/event-stream"})


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_MODEL", "m")
    monkeypatch.setattr("ziro.core.embeddings.EmbeddingsProvider.start_warming", lambda *a, **k: None)
    for provider in ("OPENAI", "OPENROUTER", "ANTHROPIC"):
        monkeypatch.setenv(f"{provider}_API_KEY", "test")
    monkeypatch.setattr("ziro.llm.providers.openrouter.catalog._catalog", lambda: {})
    monkeypatch.setattr("ziro.llm.providers.openrouter.catalog.supports_parameter", lambda *_: True)
    server = Gateway(costs=(0.012,))

    def respond(request):
        if request.url.path.endswith("/messages"):
            return _anthropic(json.loads(request.content).get("stream", False))
        response = server.respond(request)
        if json.loads(request.content).get("response_format"):
            body = response.json()
            body["choices"][0]["message"]["content"] = json.dumps(
                {"allowed": True, "reason": "ok", "category": "safe"})
            return httpx.Response(200, json=body)
        return response

    transport = httpx.MockTransport(respond)
    for client in (httpx.Client, httpx.AsyncClient):
        monkeypatch.setattr(client, "_transport_for_url", lambda *_: transport)
    return server
