"""Per-request session headers for custom gateways (OpenCode's x-opencode-session).

A header value holding ``{thread_id}`` is filled from the call's thread id on
every request; OpenCode endpoints get that header by default, because without
it the gateway answers ``400 MissingSessionID``."""

from __future__ import annotations

import httpx
import pytest

from ziro.core.version import ziro_version
from ziro.llm.adapter import session_headers, split_session_headers
from ziro.llm.custom import CustomConnection, gateway_session_headers
from ziro.llm.models import Connection, GenParams


def test_split_keeps_static_and_templates_apart():
    static, templates = split_session_headers(
        {"X-Org": "acme", "x-opencode-session": "{thread_id}", "x-s": "{session_id}"}
    )
    assert static == {"X-Org": "acme"}
    assert templates == {"x-opencode-session": "{thread_id}", "x-s": "{session_id}"}


def test_session_headers_fill_thread_id_or_fallback():
    t = {"x-opencode-session": "{thread_id}"}
    cfg = {"configurable": {"thread_id": "T-1"}}
    assert session_headers(t, cfg, "fb") == {"x-opencode-session": "T-1"}  # type: ignore[arg-type]
    assert session_headers(t, None, "fb") == {"x-opencode-session": "fb"}


_OPENCODE = {"x-opencode-session": "{session_hash}", "User-Agent": f"ziro/{ziro_version()}"}


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://opencode.ai/zen/go/v1", _OPENCODE),
        ("https://api.opencode.ai/v1", _OPENCODE),
        ("https://notopencode.ai/v1", {}),
        ("https://api.acme/v1", {}),
        ("", {}),
    ],
)
def test_gateway_defaults(url, expected):
    assert gateway_session_headers(url) == expected


def test_user_header_overrides_gateway_default(monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "k")
    conn = CustomConnection(
        "OpenCode", "https://opencode.ai/zen/go/v1", {"X-OpenCode-Session": "fixed", "user-agent": "mine"}
    ).resolve()
    assert conn.headers == {"X-OpenCode-Session": "fixed", "user-agent": "mine"}


def _capture() -> tuple[list[dict], httpx.MockTransport]:
    seen: list[dict] = []

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(dict(req.headers))
        if "/messages" in str(req.url):
            return httpx.Response(200, json={
                "id": "m", "type": "message", "role": "assistant", "model": "x",
                "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1}})
        return httpx.Response(200, json={
            "id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"},
                         "finish_reason": "stop"}]})

    return seen, httpx.MockTransport(handle)


def _conn(url: str) -> Connection:
    return Connection(api_key="k", base_url=url,
                      headers={"X-Org": "acme", "x-opencode-session": "{thread_id}"})


def test_openai_adapter_sends_thread_header_after_bind_tools():
    from ziro.llm.providers.openai.adapter import OpenAIAdapter

    seen, transport = _capture()
    adapter = OpenAIAdapter.build(model="m", connection=_conn("http://gw/v1"), params=GenParams())
    adapter.chat_model.client._client._client = httpx.Client(transport=transport)
    adapter.bind_tools([]).invoke("hi", {"configurable": {"thread_id": "T-9"}})
    adapter.invoke("hi")  # no thread: the adapter's stable fallback id
    adapter.invoke("hi")
    assert seen[0]["x-opencode-session"] == "T-9"
    assert seen[0]["x-org"] == "acme"
    assert seen[1]["x-opencode-session"] == seen[2]["x-opencode-session"] != "T-9"


def test_anthropic_adapter_sends_thread_header():
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

    seen, transport = _capture()
    adapter = AnthropicAdapter.build(model="claude-x", connection=_conn("http://gw"),
                                     params=GenParams(max_tokens=16))
    adapter.chat_client._client._client = httpx.Client(transport=transport)
    adapter.invoke("hi", {"configurable": {"thread_id": "T-3"}})
    assert seen[0]["x-opencode-session"] == "T-3"
    assert seen[0]["x-org"] == "acme"
