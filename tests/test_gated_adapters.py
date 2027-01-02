"""Adapters follow the limits of the provider in use (F61): a provider with a model list of
its own gates the request; every other provider sends what it sent before."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool

import ziro.core.config as config
import ziro.llm.custom as custom
import ziro.llm.registry as registry
from tests.test_provider_usage import Gateway
from tests.usage_gateway import _anthropic
from tests.test_catalog_models import BARE, DEEPSEEK, SONNET
from ziro.compaction.models import CompactionConfig
from ziro.core.version import ziro_version
from ziro.hooks.cc import _prompt_llm
from ziro.llm.adapter import LLMAdapter
from ziro.llm.catalog import catalog_entry, catalog_key_names
from ziro.llm.not_connected import NotConnected
from ziro.llm.usage_handler import reporting_copy
from ziro.memory.models import MemoryConfig
from ziro.usage import UsageEvent

BEFORE = Path(__file__).parent / "fixtures" / "requests_before_f61.json"
THREAD = "job::some-user::1"


class Wire:
    """Every request the real clients send, answered in memory."""

    def __init__(self) -> None:
        self.refusals: list[str] = []
        self.sent: list[httpx.Request] = []  # the chat requests
        self.lists: dict[str, object] = {
            "/models": DEEPSEEK,
            "/inference/v1/models": {"data": [SONNET, BARE, {**SONNET, "id": "deepseek-v4-pro"}]},
            "/inference/go/v1/models": {"data": [SONNET]},
            "/api/tags": {"models": [{"name": "plain:latest", "digest": "1"}]},
            "/api/ps": {"models": [{"name": "plain:latest", "context_length": 4096}]},
            "/api/show": {"capabilities": ["completion", "tools"]},
        }

    def respond(self, request: httpx.Request) -> httpx.Response:
        if (answer := self.lists.get(request.url.path)) is not None:
            return httpx.Response(200, json=answer)
        self.sent.append(request)
        if self.refusals:
            return httpx.Response(400, json={"type": "error", "error": {
                "type": "invalid_request_error", "message": self.refusals.pop(0),
            }})
        if request.url.path.endswith("/messages"):
            return _anthropic(json.loads(request.content).get("stream", False))
        return Gateway().respond(request)

    @property
    def body(self) -> dict:
        return json.loads(self.sent[-1].content)

    @property
    def headers(self) -> httpx.Headers:
        return self.sent[-1].headers


@pytest.fixture(autouse=True)
def wire(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Wire]:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.endswith("_MODEL") or name in catalog_key_names() or name.startswith("ANTHROPIC_"):
            monkeypatch.delenv(name)
    for name in ("OPENROUTER", "ANTHROPIC", "OPENAI", "DEEPSEEK", "OPENCODE", "ACME", "CORP", "MINE", "MINE_TOO"):
        monkeypatch.setenv(f"{name}_API_KEY", f"key-{name.lower()}")
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "cache_salt").write_text("ab" * 32, encoding="utf-8")
    monkeypatch.setattr("ziro.llm.providers.openrouter.catalog._catalog", lambda: {})
    monkeypatch.setattr("ziro.llm.providers.openai.catalog._fetch_models", lambda: [])
    monkeypatch.setattr("ziro.llm.providers.anthropic.catalog._fetch_models", lambda: [])
    wire = Wire()
    transport = httpx.MockTransport(wire.respond)
    for client in (httpx.Client, httpx.AsyncClient):
        monkeypatch.setattr(client, "_transport_for_url", lambda *_: transport)
    before = dict(registry._PROVIDERS)
    yield wire
    registry._PROVIDERS.clear()
    registry._PROVIDERS.update(before)


@tool
def look(path: str) -> str:
    """Look at a path."""
    return path


def _ask(adapter: LLMAdapter) -> None:
    adapter.invoke([SystemMessage("be brief"), HumanMessage("hi")], {"configurable": {"thread_id": THREAD}})


def _own_entries() -> None:
    for label, style, url in (("acme", "openai", "https://acme.example/v1"), ("corp", "anthropic", "https://corp.example")):
        custom.save_custom_provider(label, style=style, base_url=url, models=["m"],
                                    headers={"X-Org": "o", "X-Chat": "{thread_id}"})
        custom.sync_custom_provider(label)


_PAIRS = {"openrouter": "anthropic/claude-sonnet-5", "anthropic": "claude-sonnet-5", "openai": "o3",
          "acme": "m", "corp": "m"}


def _requests(wire: Wire) -> dict[str, dict]:
    """Every kind of call on the native three and on the user's own entries."""
    out: dict[str, dict] = {}

    def record(name: str, build: Callable[[], LLMAdapter], tools: bool = False) -> None:
        adapter = build()
        _ask(adapter.bind_tools([look]) if tools else adapter)
        # The SDKs' own version and platform headers change with the machine.
        headers = {k: v for k, v in sorted(wire.headers.items())
                   if not k.startswith("x-stainless") and k not in ("user-agent", "content-length", "accept-encoding")}
        out[name] = {"url": str(wire.sent[-1].url), "headers": headers,
                     "agent": wire.headers["user-agent"].split("/")[0], "body": wire.body}

    _own_entries()
    for provider, model in _PAIRS.items():
        for effort in (None, "", "off", "none", "medium", "max"):
            record(f"{provider} chat {effort}", lambda: registry.build_adapter(
                provider, model=model, max_tokens=900, reasoning_effort=effort, temperature=0.5), tools=True)
        record(f"{provider} no limit", lambda: registry.build_adapter(provider, model=model))
        record(f"{provider} summary", lambda: config.get_summary_llm(CompactionConfig(), model, provider=provider))
        record(f"{provider} reflection", lambda: config.get_reflection_llm(MemoryConfig(), model, provider=provider))
        record(f"{provider} hook", lambda: _prompt_llm(provider))
    return out


def test_own_entries_and_native_providers_send_the_same_as_before(wire: Wire) -> None:
    """``BEFORE`` was recorded on the commit before the adapters knew a gate."""
    assert _requests(wire) == json.loads(BEFORE.read_text(encoding="utf-8"))


def _connect(label: str, *models: str, headers: dict[str, str] | None = None) -> None:
    row = catalog_entry(label)
    assert row is not None
    custom.save_custom_provider(label, catalog=label, style=row.style, base_url=row.base_url,
                                headers=headers or {}, models=list(models))
    custom.sync_custom_provider(label)


def _sent(wire: Wire, provider: str, model: str, effort: str | None) -> tuple[object, object]:
    _ask(registry.build_adapter(provider, model=model, max_tokens=900, reasoning_effort=effort).bind_tools([look]))
    return wire.body.get("thinking"), wire.body.get("output_config")


def test_deepseek_levels(wire: Wire) -> None:
    _connect("deepseek", "deepseek-flash")

    def sent(effort: str | None) -> tuple[object, object]:
        return _sent(wire, "deepseek", "deepseek-flash", effort)

    adaptive, off = {"type": "adaptive"}, {"type": "disabled"}
    assert sent("high") == sent("xhigh") == (adaptive, {"effort": "high"})
    assert sent("medium") == (adaptive, {"effort": "low"})
    assert sent("max") == (adaptive, {"effort": "max"})
    assert sent("off") == sent("none") == (off, None)
    assert sent("") == sent(None) == (None, None)
    assert wire.headers["x-api-key"] == "key-deepseek" and "authorization" not in wire.headers
    assert str(wire.sent[-1].url) == "https://api.deepseek.com/anthropic/v1/messages"


def test_opencode_thinking_controls(wire: Wire) -> None:
    _connect("opencode-zen", "claude-sonnet-5-5")
    assert _sent(wire, "opencode-zen", "claude-sonnet-5-5", "medium") == ({"type": "adaptive"}, {"effort": "medium"})
    assert _sent(wire, "opencode-zen", "claude-sonnet-5-5", "off") == ({"type": "disabled"}, None)
    assert _sent(wire, "opencode-zen", "claude-sonnet-5-5", None) == (None, None)
    assert _sent(wire, "opencode-zen", "glm-5.3", "off") == (None, None)
    assert _sent(wire, "opencode-zen", "glm-5.3", "high") == (None, None)  # the list says nothing about its levels
    assert _sent(wire, "opencode-zen", "deepseek-v4-pro", "off") == ({"type": "disabled"}, None)


def test_opencode_background_request_uses_model_capabilities(wire: Wire) -> None:
    _connect("opencode-go", "claude-sonnet-5-5")
    _ask(config.get_summary_llm(CompactionConfig(), "claude-sonnet-5-5", provider="opencode-go"))
    assert wire.body["thinking"] == {"type": "disabled"} and "temperature" not in wire.body


_TEMPERATURE = "[invalid_request_error] `temperature` is deprecated for this model."
_MUSE = "Upstream request failed: [invalid_request_error] reasoning_effort 'none' is not supported for model 'muse-ember-1.1'..."
_SUBQ = "Upstream request failed: [unsupported_value] Thinking cannot be disabled for this model."


@pytest.mark.parametrize("how", ["invoke", "ainvoke", "stream", "astream"])
@pytest.mark.parametrize("model,refusal", [("muse-ember-1.1", _MUSE), ("subq-savant-1.5", _SUBQ)],
                         ids=["muse", "subq"])
def test_opencode_refusals_drop_one_field_per_retry(wire: Wire, how: str, model: str, refusal: str) -> None:
    wire.lists["/inference/go/v1/models"] = {"data": [
        {"id": model, "capabilities": {"reasoning": {"supported": True}}},
    ]}
    _connect("opencode-go", model)
    base = registry.build_adapter("opencode-go", model=model, reasoning_effort="none", temperature=0)
    adapter = base.bind_tools([look])
    other = base.bind_tools([look])
    messages = [HumanMessage("hi")]
    wire.refusals = [_TEMPERATURE, "cache_control: unknown field", refusal]

    async def drain() -> None:
        assert [chunk async for chunk in adapter.astream(messages)]

    if how == "invoke":
        adapter.invoke(messages)
    elif how == "ainvoke":
        asyncio.run(adapter.ainvoke(messages))
    elif how == "stream":
        assert list(adapter.stream(messages))
    else:
        asyncio.run(drain())
    _ask(other)
    _ask(base)
    bodies = [json.loads(r.content) for r in wire.sent]
    assert [b.get("temperature", "absent") for b in bodies] == [0] + ["absent"] * 5
    assert [b"cache_control" in r.content for r in wire.sent] == [True, True] + [False] * 4
    assert [b.get("thinking") for b in bodies] == [{"type": "disabled"}] * 3 + [None] * 3


@pytest.mark.parametrize("provider", ["anthropic", "corp"])
def test_temperature_refusal_without_gate_or_tools(wire: Wire, provider: str) -> None:
    _own_entries()
    adapter = registry.build_adapter(provider, model=_PAIRS[provider], temperature=0, reasoning_effort="off")
    wire.refusals = [_TEMPERATURE]
    _ask(adapter)
    _ask(adapter.bind_tools([look]))
    assert [json.loads(r.content).get("temperature", "absent") for r in wire.sent] == [0, "absent", "absent"]


def test_ollama_model_without_thinking_gets_no_level(wire: Wire) -> None:
    _connect("ollama", "plain")
    for effort in ("high", "off", "none", None):
        adapter = registry.build_adapter("ollama", model="plain", max_tokens=900, reasoning_effort=effort)
        _ask(adapter)
        assert "reasoning_effort" not in wire.body and wire.body["max_completion_tokens"] == 900
    assert (adapter.context_window(), adapter.max_output_tokens()) == (4096, 1024)
    assert adapter.supports("reasoning") is False
    assert not any("key-" in value for value in wire.headers.values())


def test_ollama_model_that_thinks_can_be_told_not_to(wire: Wire) -> None:
    wire.lists["/api/show"] = {"capabilities": ["completion", "thinking"]}
    _connect("ollama", "plain")
    sent = []
    for effort in ("high", "max", "off", "none", ""):
        _ask(registry.build_adapter("ollama", model="plain", reasoning_effort=effort))
        sent.append(wire.body.get("reasoning_effort"))
    assert sent == ["high", "high", "none", "none", None]


def test_background_calls_do_not_think_on_deepseek(wire: Wire) -> None:
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.graph.graph import _extraction_llm

    _connect("deepseek", "deepseek-flash")
    profile = get_agent_profile("default")
    adapters = [
        config.get_summary_llm(CompactionConfig(), "deepseek-flash", provider="deepseek"),  # also writes the titles
        config.get_reflection_llm(MemoryConfig(), "deepseek-flash", provider="deepseek"),
        _extraction_llm(profile, MemoryConfig(), "deepseek-flash", "deepseek"),
        _prompt_llm("deepseek"),
    ]
    for adapter in adapters:
        _ask(adapter)
        assert wire.body["model"] == "deepseek-flash" and wire.body["thinking"] == {"type": "disabled"}


@pytest.mark.parametrize("label", ["opencode-zen", "opencode-go"])
def test_opencode_headers(wire: Wire, label: str) -> None:
    _connect(label, "claude-sonnet-5-5")
    adapter = registry.build_adapter(label, model="claude-sonnet-5-5")
    _ask(adapter)
    first = wire.headers
    assert first["authorization"] == "Bearer key-opencode" and first["user-agent"] == f"ziro/{ziro_version()}"
    session = first["x-opencode-session"]
    assert len(session) == 32 and set(session) <= set("0123456789abcdef")
    _ask(adapter.bind_tools([look]))
    assert wire.headers["x-opencode-session"] == session
    adapter.invoke("hi", {"configurable": {"thread_id": "another"}})
    assert wire.headers["x-opencode-session"] != session


def test_raw_thread_id_is_not_sent_to_opencode(wire: Wire) -> None:
    _connect("opencode-zen", "claude-sonnet-5-5")
    for label, style in (("mine", "openai"), ("mine-too", "anthropic")):  # the user's own entries too
        custom.save_custom_provider(label, style=style, base_url="https://opencode.ai/zen/go/v1", headers={}, models=["m"])
        custom.sync_custom_provider(label)
    for thread in (THREAD, f"{THREAD}::sub::helper::2"):
        for label in ("opencode-zen", "mine", "mine-too"):
            registry.build_adapter(label, model="claude-sonnet-5-5").invoke("hi", {"configurable": {"thread_id": thread}})
            request = wire.sent[-1]
            assert "some-user" not in str(request.headers.raw) + str(request.url) + request.content.decode()
            assert len(request.headers["x-opencode-session"]) == 32
            assert request.headers.get_list("user-agent") == [f"ziro/{ziro_version()}"]


def test_user_written_thread_id_header_is_kept(wire: Wire) -> None:
    _connect("opencode-zen", "claude-sonnet-5-5",
             headers={"X-OpenCode-Session": "{thread_id}", "authorization": "Bearer mine"})
    _ask(registry.build_adapter("opencode-zen", model="claude-sonnet-5-5"))
    assert wire.headers.get_list("x-opencode-session") == [THREAD]
    assert wire.headers.get_list("authorization") == ["Bearer mine"]


def test_an_exported_anthropic_token_stays_here(wire: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "anthropic-token")
    _connect("deepseek", "deepseek-flash")
    _connect("opencode-zen", "claude-sonnet-5-5")
    for provider, model in (("deepseek", "deepseek-flash"), ("opencode-zen", "claude-sonnet-5-5")):
        _ask(registry.build_adapter(provider, model=model))
        assert "anthropic-token" not in str(wire.headers.raw)
    for name in ("DEEPSEEK_API_KEY", "OPENCODE_API_KEY"):
        monkeypatch.setenv(name, "")
    for provider in ("deepseek", "opencode-zen"):  # without a key of its own nothing is sent at all
        with pytest.raises(NotConnected):
            _ask(registry.build_adapter(provider, model="m"))


def test_rebuilt_adapter_keeps_the_gate(wire: Wire) -> None:
    _connect("deepseek", "deepseek-flash")
    events: list[UsageEvent] = []
    other: list[UsageEvent] = []
    first = registry.build_adapter("deepseek", model="deepseek-flash", max_tokens=300, reasoning_effort="low",
                                   on_usage=events.append)
    more = registry.raise_max_tokens_adapter(first)
    lower = registry.lower_effort_adapter(first)
    assert more is not None and lower is not None
    for adapter, tokens, thinking in ((more, 600, "adaptive"), (lower, 300, "disabled"),
                                      (lower.bind_tools([look]), 300, "disabled"),
                                      (reporting_copy(first, other.append), 300, "adaptive")):
        _ask(adapter)
        assert (wire.body["max_tokens"], wire.body["thinking"]["type"]) == (tokens, thinking)
        assert (adapter.context_window(), adapter.max_output_tokens()) == (1048576, 393216)
    assert [e.provider for e in events] == ["deepseek"] * 3 and [e.provider for e in other] == ["deepseek"]


def test_an_adapter_without_the_gate_argument_still_builds(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from ziro.llm.providers.openai.adapter import OpenAIAdapter

    class Old(OpenAIAdapter):
        @classmethod
        def build(cls, *, model, connection, params, retry_cfg=None):  # type: ignore[no-untyped-def, override]
            return super().build(model=model, connection=connection, params=params, retry_cfg=retry_cfg)

    spec = registry.get_provider("openai")
    monkeypatch.setitem(registry._PROVIDERS, "old", replace(spec, name="old", adapter_loader=lambda: Old))
    assert registry.build_adapter("old", model="m").model == "m"


def test_think_asks_the_active_provider() -> None:
    from types import SimpleNamespace

    from ziro_cli.commands.builtins import _think

    _connect("ollama", "plain")
    _connect("deepseek", "deepseek-flash")

    def said(provider: str, model: str) -> str:
        out: list[str] = []
        session = SimpleNamespace(reasoning_effort=None, active_model=model, active_provider=provider,
                                  profile=SimpleNamespace(model=None, provider=None), pending_coro=None,
                                  rebuild_for_effort=lambda e: e)
        _think(session, "high", SimpleNamespace(print=lambda *a, **k: out.append(str(a[0]))))  # type: ignore[arg-type]
        return " ".join(out)

    assert "does not support reasoning" in said("ollama", "plain")
    assert "does not support reasoning" not in said("deepseek", "deepseek-flash")
