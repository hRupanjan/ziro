"""F54 cache routing hints: the per-thread key (root of the fork chain), the
``models.yaml`` opt-out, OpenAI ``prompt_cache_key`` and OpenRouter
``x-session-id``."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ziro.llm.adapter import cache_routing_key, routing_hints_enabled
from ziro.state import threads_index as ti
from ziro.state.threads_index import fork_root


def _k(raw: str) -> str:
    """The hashed key a raw root thread id is sent as (salted per home, #223)."""
    import hashlib
    import hmac

    from ziro.llm.adapter import _install_salt

    return hmac.new(_install_salt(), f"ziro-cache-routing:v1:{raw}".encode(), hashlib.sha256).hexdigest()[:32]

_CHAIN = {
    "C": {"forked_from": {"thread": "B", "message_id": "m2"}},
    "B": {"forked_from": {"thread": "A", "message_id": "m1"}},
    "A": {},
}


@pytest.fixture
def index(tmp_path, monkeypatch):
    path = tmp_path / "threads.json"
    monkeypatch.setattr(ti, "index_path", lambda: path)

    def write(data: dict) -> None:
        path.write_text(json.dumps(data))

    return write


def test_fork_root_without_forked_from_is_thread_id(index):
    assert fork_root("T") == "T"
    index({"T": {"user": "u"}})
    assert fork_root("T") == "T"


def test_fork_of_fork_resolves_to_root(index):
    index(_CHAIN)
    assert fork_root("C") == "A"


def test_fork_root_cycle_guard(index):
    index({"A": {"forked_from": {"thread": "B"}}, "B": {"forked_from": {"thread": "A"}}})
    assert fork_root("A") == "B"


def test_cache_routing_key(index):
    index(_CHAIN)
    assert cache_routing_key({"configurable": {"thread_id": "C"}}, "fb") == _k("A")
    assert cache_routing_key(None, "fb") == _k("fb")
    assert cache_routing_key({"configurable": {"thread_id": "run1::m0"}}, "fb") == _k("run1::m0")


def test_cache_routing_key_hides_raw_thread_id(index):
    raw = "job::alice@example.com::1a2b3c4d"
    key = cache_routing_key({"configurable": {"thread_id": raw}}, "fb")
    assert len(key) == 32 and key.isalnum() and key.isascii()
    assert "alice" not in key and key != raw


def test_routing_hints_opt_out_from_models_yaml():
    assert routing_hints_enabled() is True
    home = Path(os.environ["ZIRO_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "models.yaml").write_text("cache:\n  routing_hints: false\n")
    assert routing_hints_enabled() is False
    (home / "models.yaml").write_text('cache:\n  routing_hints: "false"\n')
    assert routing_hints_enabled() is False


def _capture(reject_key: bool = False):
    import httpx

    seen: list[dict] = []

    def handle(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append({"headers": dict(req.headers), "body": body})
        if reject_key and "prompt_cache_key" in body:
            return httpx.Response(400, json={"error": {
                "message": "Unrecognized request argument supplied: prompt_cache_key"}})
        if body.get("stream"):
            chunk = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
                     "choices": [{"index": 0, "delta": {"role": "assistant", "content": "ok"},
                                  "finish_reason": "stop"}]}
            sse = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, content=sse.encode(),
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={
            "id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"},
                         "finish_reason": "stop"}]})

    return seen, httpx.MockTransport(handle)


def _openai(transport, headers: dict[str, str] | None = None):
    import httpx

    from ziro.llm.models import Connection, GenParams
    from ziro.llm.providers.openai.adapter import OpenAIAdapter

    conn = Connection(api_key="k", base_url="http://gw/v1", headers=headers or {})
    adapter = OpenAIAdapter.build(model="m", connection=conn, params=GenParams())
    adapter.chat_model.client._client._client = httpx.Client(transport=transport)
    return adapter


def _cfg(thread: str) -> dict:
    return {"configurable": {"thread_id": thread}}


def test_openai_sends_prompt_cache_key_thread_id(index):
    seen, transport = _capture()
    _openai(transport).bind_tools([]).invoke("hi", _cfg("T-9"))  # type: ignore[arg-type]
    assert seen[0]["body"]["prompt_cache_key"] == _k("T-9")


def test_openai_fork_keys_on_origin(index):
    index(_CHAIN)
    seen, transport = _capture()
    _openai(transport).invoke("hi", _cfg("C"))  # type: ignore[arg-type]
    assert seen[0]["body"]["prompt_cache_key"] == _k("A")


def test_openai_subagent_keys_on_run_thread(index):
    seen, transport = _capture()
    _openai(transport).invoke("hi", _cfg("run1::m0"))  # type: ignore[arg-type]
    assert seen[0]["body"]["prompt_cache_key"] == _k("run1::m0")


def test_openai_no_thread_uses_stable_fallback(index):
    seen, transport = _capture()
    adapter = _openai(transport)
    adapter.invoke("hi")
    adapter.invoke("hi")
    first = seen[0]["body"]["prompt_cache_key"]
    assert first and first == seen[1]["body"]["prompt_cache_key"]


def test_openai_routing_hints_off_sends_no_key(index, monkeypatch):
    monkeypatch.setattr("ziro.llm.adapter.routing_hints_enabled", lambda: False)
    seen, transport = _capture()
    _openai(transport).invoke("hi", _cfg("T-9"))  # type: ignore[arg-type]
    assert "prompt_cache_key" not in seen[0]["body"]


def test_rejected_prompt_cache_key_dropped_after_first_rejection(index, monkeypatch):
    from unittest.mock import MagicMock

    from ziro.llm.providers.openai import adapter as mod

    warn = MagicMock()
    monkeypatch.setattr(mod.logger, "warning", warn)
    seen, transport = _capture(reject_key=True)
    adapter = _openai(transport)
    assert adapter.bind_tools([]).invoke("hi", _cfg("T-1")).content == "ok"  # type: ignore[arg-type]
    assert adapter.invoke("hi", _cfg("T-1")).content == "ok"  # type: ignore[arg-type]
    assert len(seen) == 3
    assert "prompt_cache_key" in seen[0]["body"]
    assert "prompt_cache_key" not in seen[1]["body"]
    assert "prompt_cache_key" not in seen[2]["body"]
    warn.assert_called_once()


def test_rejected_prompt_cache_key_stream_retries_before_first_chunk(index):
    seen, transport = _capture(reject_key=True)
    adapter = _openai(transport)
    chunks = list(adapter.stream("hi", _cfg("T-1")))  # type: ignore[arg-type]
    assert chunks
    assert "prompt_cache_key" not in seen[-1]["body"]


def _openrouter(transport, headers: dict[str, str] | None = None):
    import httpx

    from ziro.llm.models import Connection, GenParams
    from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter

    conn = Connection(api_key="k", base_url="http://or/v1", headers=headers or {})
    adapter = OpenrouterAdapter.build(model="m", connection=conn, params=GenParams())
    adapter.chat_model.client._client._client = httpx.Client(transport=transport)
    return adapter


def test_openrouter_sends_x_session_id(index):
    seen, transport = _capture()
    _openrouter(transport, {"HTTP-Referer": "https://ziro"}).bind_tools([]).invoke(
        "hi", _cfg("T-1"))  # type: ignore[arg-type]
    assert seen[0]["headers"]["x-session-id"] == _k("T-1")
    assert seen[0]["headers"]["http-referer"] == "https://ziro"


def test_openrouter_fork_keys_on_root(index):
    index(_CHAIN)
    seen, transport = _capture()
    _openrouter(transport).invoke("hi", _cfg("C"))  # type: ignore[arg-type]
    assert seen[0]["headers"]["x-session-id"] == _k("A")


def test_openrouter_user_header_wins(index):
    seen, transport = _capture()
    _openrouter(transport, {"X-Session-Id": "mine"}).invoke("hi", _cfg("T-1"))  # type: ignore[arg-type]
    assert seen[0]["headers"]["x-session-id"] == "mine"


def test_openrouter_routing_hints_off_sends_no_session(index, monkeypatch):
    monkeypatch.setattr("ziro.llm.adapter.routing_hints_enabled", lambda: False)
    seen, transport = _capture()
    _openrouter(transport).invoke("hi", _cfg("T-1"))  # type: ignore[arg-type]
    assert "x-session-id" not in seen[0]["headers"]


def test_openrouter_thread_template_filled(index):
    seen, transport = _capture()
    _openrouter(transport, {"x-trace": "{thread_id}"}).invoke("hi", _cfg("T-2"))  # type: ignore[arg-type]
    assert seen[0]["headers"]["x-trace"] == "T-2"


def test_openrouter_stream_sends_x_session_id(index):
    seen, transport = _capture()
    list(_openrouter(transport).stream("hi", _cfg("T-3")))  # type: ignore[arg-type]
    assert seen[0]["headers"]["x-session-id"] == _k("T-3")


def test_openrouter_non_ascii_thread_id_still_sends(index):
    seen, transport = _capture()
    out = _openrouter(transport).invoke("hi", _cfg("café-1"))  # type: ignore[arg-type]
    assert out.content == "ok"
    assert seen[0]["headers"]["x-session-id"] == _k("café-1")
