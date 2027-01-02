"""Model lists and limits of the catalog providers (F61). The JSON is the one on the vendors' pages
(read 2027-01-01): api-docs.deepseek.com/api/list-models, opencode.ai/docs/console/api/models,
docs.ollama.com/api/tags, /api/ps and /api-reference/show-model-details."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from loguru import logger

import ziro.llm.catalog_models as cm
import ziro.llm.custom as custom
import ziro.llm.registry as registry
from ziro.compaction.models import CompactionConfig
from ziro.compaction.window import resolve_context_window, resolve_output_budget, usable_input_budget
from ziro.llm.capabilities import model_capabilities
from ziro.llm.catalog import catalog_entry

KEY = "sk-marker-key"

DEEPSEEK = {"object": "list", "data": [
    {"id": "deepseek-flash", "object": "model", "owned_by": "deepseek", "name": "DeepSeek-V4.1-Flash",
     "context_window": 1048576, "max_output_tokens": 393216, "input_modalities": ["text", "image"],
     "output_modalities": ["text"],
     "effort": {"supported_levels": ["low", "high", "max"], "default_level": "high"}},
    {"id": "deepseek-v4-pro", "object": "model", "owned_by": "deepseek", "name": "DeepSeek-V4-Pro",
     "context_window": 1048576, "max_output_tokens": 393216, "input_modalities": ["text"],
     "output_modalities": ["text"],
     "effort": {"supported_levels": ["low", "high", "max"], "default_level": "high"}},
]}
SONNET = {
    "id": "claude-sonnet-5-5", "object": "model", "created": 1795006281, "owned_by": "opencode",
    "name": "Claude Sonnet 5.5", "type": "chat", "limit": {"context": 1000000, "output": 128000},
    "cost": {"text": {"input": {"price": 2, "cache": {"read": 0.1, "write": 2.5}}, "output": {"price": 10}}},
    "modalities": {"input": ["text", "image/jpeg", "image/png", "application/pdf"], "output": ["text"]},
    "capabilities": {"tools": {"supported": True}, "temperature": False,
                     "reasoning": {"supported": True, "effort": ["low", "medium", "high", "xhigh", "max"]}},
}
BARE = {"id": "glm-5.3", "object": "model", "created": 1, "owned_by": "opencode", "name": "glm-5.3"}
FREE = {**SONNET, "id": "free-chat", "cost": {"text": {"input": {"price": 0, "cache": {"read": 0}},
                                                       "output": {"price": 0}}}}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", KEY)
    monkeypatch.setenv("OPENCODE_API_KEY", KEY)
    before = dict(registry._PROVIDERS)
    yield tmp_path / "home"
    registry._PROVIDERS.clear()
    registry._PROVIDERS.update(before)


class Server:
    """Answers by path. ``answers`` may hold JSON, a response, an exception or a function of the request."""

    def __init__(self, answers: dict[str, object]) -> None:
        self.answers = answers
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.get(request.url.path, httpx.Response(404))
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    def source(self, provider: str, *models: str, context_length: int | None = None,
               base_url: str = "") -> cm.CatalogCapabilities:
        row = catalog_entry(provider)
        assert row is not None
        return cm.CatalogCapabilities(row, base_url=base_url or row.base_url, key_env=row.key_env, models=list(models),
                                      context_length=context_length, transport=httpx.MockTransport(self))


def _ollama(*, ps: int | None = None, own: int = 131072, capabilities: tuple[str, ...] = ("completion", "tools"),
            thinking: dict[str, object] | None = None, names: tuple[str, ...] = ("gemma4:latest",)) -> Server:
    show: dict[str, object] = {"capabilities": list(capabilities),
                               "model_info": {"general.architecture": "gemma4", "gemma4.context_length": own}}
    if thinking is not None:
        show["thinking"] = thinking
    return Server({
        "/api/tags": {"models": [{"name": n, "model": n, "digest": "c6eb"} for n in names]},
        "/api/ps": {"models": [{"name": names[0], "model": names[0], "context_length": ps}] if ps else []},
        "/api/show": show,
    })


def _clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], None]:
    offset = [0.0]
    monkeypatch.setattr(cm, "_now", lambda: time.monotonic() + offset[0])

    def forward(seconds: float) -> None:
        offset[0] += seconds

    return forward


def _until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def test_deepseek_fields() -> None:
    server = Server({"/models": DEEPSEEK})
    source = server.source("deepseek")
    flash, pro = source.models()
    assert (flash.id, flash.context, flash.max_output) == ("deepseek-flash", 1048576, 393216)
    assert flash.modalities == {"text", "image"} and pro.modalities == {"text"}
    assert source.efforts("deepseek-flash") == {"low", "high", "max"}
    assert source.thinks_by_default("deepseek-flash") and source.supports_parameter("deepseek-flash", "tools")
    (request,) = server.requests
    assert str(request.url) == "https://api.deepseek.com/models"
    assert request.headers["authorization"] == f"Bearer {KEY}"


def test_opencode_fields() -> None:
    source = Server({"/inference/v1/models": {"data": [
        SONNET, {**SONNET, "id": "small-input", "limit": {"context": 400000, "input": 272000, "output": 128000}},
        {"id": "deepseek-v4-pro"}, {**SONNET, "id": "plain", "capabilities": {"tools": {"supported": False}}},
    ]}}).source("opencode-zen")
    assert source.context_length("claude-sonnet-5-5") == 1000000
    assert source.max_completion_tokens("claude-sonnet-5-5") == 128000
    assert source.input_modalities("claude-sonnet-5-5") == {"text", "image", "file"}
    assert source.efforts("claude-sonnet-5-5") == {"low", "medium", "high", "xhigh", "max"}
    assert source.context_length("small-input") == 272000
    assert source.thinks_by_default("claude-sonnet-5-5") and source.thinks_by_default("deepseek-v4-pro")
    assert not source.thinks_by_default("plain")
    assert source.supports_parameter("claude-sonnet-5-5", "temperature") is False
    assert source.supports_parameter("plain", "reasoning") is source.supports_parameter("plain", "tools") is False


def test_old_opencode_cache_picks_up_capabilities_on_refresh() -> None:
    server = Server({"/inference/go/v1/models": {"data": [BARE]}})
    assert server.source("opencode-go").supports_parameter("glm-5.3", "temperature") is True
    server.answers["/inference/go/v1/models"] = {"data": [
        {**BARE, "capabilities": {"temperature": False, "reasoning": {"supported": True}}},
    ]}
    cached = server.source("opencode-go")
    assert not cached.thinks_by_default("glm-5.3") and len(server.requests) == 1
    old = time.time() - cm._TTL_S - 60
    os.utime(cm.catalog_cache_path("opencode-go"), (old, old))
    fresh = server.source("opencode-go")
    assert fresh.supports_parameter("glm-5.3", "temperature") is False
    assert fresh.thinks_by_default("glm-5.3") and fresh.supports_parameter("glm-5.3", "reasoning")


def test_opencode_hides_free_and_non_chat_models() -> None:
    server = Server({"/inference/go/v1/models": {"data": [
        FREE, SONNET, {**SONNET, "id": "voice", "type": "speech"}, {**SONNET, "id": "no-price", "cost": {}}]}})
    assert server.source("opencode-go").list_models() == ["claude-sonnet-5-5", "no-price"]


def test_opencode_bare_items_stay() -> None:
    source = Server({"/inference/v1/models": {"data": [BARE]}}).source("opencode-zen")
    (info,) = source.models()
    assert info == cm.ModelInfo("glm-5.3")
    assert source.supports_parameter("glm-5.3", "reasoning") is None


@pytest.mark.parametrize(("ps", "saved", "own", "expected"), [
    (4096, 65536, 131072, 4096), (None, 65536, 131072, 65536), (None, None, 131072, 32768), (None, None, 8192, 8192),
])
def test_ollama_context_order(ps: int | None, saved: int | None, own: int, expected: int) -> None:
    source = _ollama(ps=ps, own=own).source("ollama", context_length=saved)
    assert source.context_length("gemma4") == source.context_length("gemma4:latest") == expected
    assert source.max_completion_tokens("gemma4") == expected // 4


def _connect(label: str, source: cm.CatalogCapabilities, *models: str) -> None:
    row = catalog_entry(label)
    assert row is not None
    custom.save_custom_provider(label, catalog=label, style=row.style, base_url=row.base_url, headers={},
                                models=list(models))
    custom.sync_custom_provider(label)
    spec = registry.get_provider(label)
    assert isinstance(spec.gate, cm.CatalogCapabilities) and spec.capabilities is spec.gate
    spec.gate._transport = source._transport


def test_small_ollama_window_leaves_room() -> None:
    _connect("ollama", _ollama(ps=4096).source("ollama"), "gemma4")
    cfg = CompactionConfig()
    assert resolve_context_window("gemma4", cfg, "ollama") == 4096
    assert resolve_output_budget("gemma4", cfg, "ollama") == 1024
    assert usable_input_budget(4096, cfg, "gemma4", "ollama") > 2048


def test_a_dead_ollama_is_not_given_a_large_window() -> None:
    server = Server({"/api/tags": httpx.ConnectError("refused")})
    source = server.source("ollama", "qwen3", context_length=8192)
    assert source.models() == [cm.ModelInfo("qwen3", 8192, 2048)]
    assert source.context_length("other") == 8192 and len(server.requests) == 1
    assert server.source("ollama", "qwen3").context_length("qwen3") == 32768


def test_ollama_capabilities() -> None:
    server = _ollama(capabilities=("completion", "vision", "thinking"), names=("a:1b", "b:1b", "c:1b"))
    shows: dict[str, object] = {
        "a:1b": server.answers["/api/show"],
        "b:1b": {"capabilities": ["embedding"]},
        "c:1b": {"capabilities": ["completion", "tools"]},
    }
    server.answers["/api/show"] = lambda request: httpx.Response(200, json=shows[json.loads(request.content)["model"]])
    source = server.source("ollama")
    assert source.list_models() == ["a:1b", "c:1b"]  # an embedding model cannot chat
    assert source.input_modalities("a:1b") == {"text", "image"} and source.input_modalities("c:1b") == {"text"}
    assert source.supports_parameter("a:1b", "tools") is False and source.supports_parameter("c:1b", "tools") is True
    assert source.efforts("a:1b") == {"low", "medium", "high"} and source.thinks_by_default("a:1b")
    assert source.efforts("c:1b") == set() and not source.thinks_by_default("c:1b")
    assert source.supports_parameter("c:1b", "reasoning") is False
    assert not any("authorization" in r.headers for r in server.requests)


@pytest.mark.parametrize(("thinking", "levels", "thinks"), [
    ({"values": [False, True], "default": True}, {"low", "medium", "high"}, True),
    ({"values": [False, True], "default": False}, {"low", "medium", "high"}, False),
    ({"values": ["low", "high", "ultra"], "default": "high"}, {"low", "high"}, True),
    ({"values": [False], "default": False}, set(), False),
])
def test_ollama_thinking_controls(thinking: dict[str, object], levels: set[str], thinks: bool) -> None:
    source = _ollama(capabilities=("completion", "thinking"), thinking=thinking).source("ollama")
    assert source.efforts("gemma4") == levels and source.thinks_by_default("gemma4") is thinks


def test_ollama_is_asked_again_after_30_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    forward = _clock(monkeypatch)
    server = _ollama(ps=4096)
    source = server.source("ollama")
    assert source.context_length("gemma4") == 4096
    server.answers["/api/ps"] = {"models": [{"name": "gemma4:latest", "context_length": 65536}]}
    forward(25)
    assert source.context_length("gemma4") == 4096 and len(server.requests) == 3
    forward(10)
    _until(lambda: source.context_length("gemma4") == 65536)
    assert [r.url.path for r in server.requests[3:]] == ["/api/tags", "/api/ps"]  # the same digest: not shown again


def test_ollama_helpers() -> None:
    server = _ollama(ps=4096)
    server.answers["/api/generate"] = {"model": "gemma4", "response": "", "done": True}
    transport = httpx.MockTransport(server)
    url = "http://192.168.1.5:11434/v1"
    assert cm.ollama_running_context(url, "gemma4", transport=transport) == 4096
    assert cm.ollama_running_context(url, "other", transport=transport) is None
    assert cm.ollama_load(url, "gemma4", transport=transport)
    assert str(server.requests[-1].url) == "http://192.168.1.5:11434/api/generate"
    assert json.loads(server.requests[-1].content) == {"model": "gemma4"}
    down = httpx.MockTransport(Server({"/api/ps": httpx.ConnectError("x"), "/api/generate": httpx.Response(500)}))
    assert cm.ollama_running_context(url, "gemma4", transport=down) is None
    assert cm.ollama_load(url, "gemma4", transport=down) is False


@pytest.mark.parametrize("answer", [
    httpx.Response(500, text=f"bad {KEY}"), httpx.Response(401, text=f"bad {KEY}"), httpx.ReadTimeout(f"late {KEY}"),
    httpx.Response(200, text=f"{{oops {KEY}"), httpx.Response(200, json=[1]), httpx.Response(200, json={"data": {}}),
    httpx.Response(200, json={"data": [1, {"id": 3}]}), httpx.Response(200, json={"data": []}),
    httpx.Response(302, headers={"location": "https://evil.example/models"}),
], ids=["500", "401", "timeout", "bad json", "list", "no list", "bad items", "empty", "redirect"])
def test_failed_read_uses_the_entry(answer: object, home: Path) -> None:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level=0)
    server = Server({"/models": answer})
    source = server.source("deepseek", "deepseek-flash")
    try:
        assert source.models() == [cm.ModelInfo("deepseek-flash")]
        assert source.context_length("deepseek-flash") is None and source.list_models() == ["deepseek-flash"]
    finally:
        logger.remove(sink)
    assert [r.url.host for r in server.requests] == ["api.deepseek.com"]  # once, and nowhere else
    assert KEY not in "".join(lines) and "model list for deepseek" in "".join(lines)
    assert not cm.catalog_cache_path("deepseek").exists()


def test_failed_read_is_tried_again_later(monkeypatch: pytest.MonkeyPatch) -> None:
    forward = _clock(monkeypatch)
    server = Server({"/models": httpx.Response(503)})
    source = server.source("deepseek", "deepseek-flash")
    assert source.context_length("deepseek-flash") is None
    server.answers["/models"] = DEEPSEEK
    forward(cm._RETRY_S + 1)
    assert source.context_length("deepseek-flash") == 1048576
    server.answers["/models"] = httpx.Response(503)
    cm.catalog_cache_path("deepseek").unlink()
    forward(cm._TTL_S + 1)
    _until(lambda: source.context_length("deepseek-flash") == 1048576 and len(server.requests) == 3)


def test_a_slow_list_does_not_hold_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cm, "_TIMEOUT_S", 0.05)
    release = threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        assert release.wait(20)
        return httpx.Response(200, json=DEEPSEEK)

    server = Server({"/models": slow})
    source = server.source("deepseek", "deepseek-flash")
    try:
        assert source.context_length("deepseek-flash") is None
        assert source.context_length("deepseek-flash") is None
    finally:
        release.set()
    _until(lambda: source.context_length("deepseek-flash") == 1048576)
    assert len(server.requests) == 1


def test_no_key_means_no_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    server = Server({"/models": DEEPSEEK})
    assert server.source("deepseek", "mine").list_models() == ["mine"] and not server.requests


def test_list_is_kept_for_a_day(home: Path) -> None:
    server = Server({"/models": DEEPSEEK})
    assert server.source("deepseek").context_length("deepseek-flash") == 1048576
    assert server.source("deepseek").context_length("deepseek-flash") == 1048576
    assert len(server.requests) == 1
    cache = cm.catalog_cache_path("deepseek")
    assert KEY not in cache.read_text(encoding="utf-8")
    old = time.time() - cm._TTL_S - 60
    os.utime(cache, (old, old))
    assert server.source("deepseek").list_models() and len(server.requests) == 2
    cache.write_text("{oops", encoding="utf-8")
    assert server.source("deepseek").list_models() == ["deepseek-flash", "deepseek-v4-pro"]
    _connect("deepseek", server.source("deepseek"))
    assert not cache.exists()  # a new sign-in starts with a new list


def test_route_capabilities_come_from_the_list() -> None:
    _connect("deepseek", Server({"/models": DEEPSEEK}).source("deepseek"), "deepseek-flash")
    caps = model_capabilities("deepseek-flash", "deepseek")
    assert (caps.vision, caps.reasoning, caps.tools, caps.context_length) == (True, True, True, 1048576)
    assert set(caps.sources.values()) == {"catalog"}


def test_only_linked_entries_get_the_list() -> None:
    custom.save_custom_provider("deepseek", style="openai", base_url="https://api.deepseek.com/v1", headers={},
                                models=["v3"])
    custom.sync_custom_provider("deepseek")
    spec = registry.get_provider("deepseek")
    assert isinstance(spec.capabilities, custom.CustomCapabilities) and spec.gate is None


def test_nothing_is_requested_at_import(home: Path) -> None:
    for label in ("deepseek", "opencode-zen", "ollama"):
        row = catalog_entry(label)
        assert row is not None
        custom.save_custom_provider(label, catalog=label, style=row.style, base_url=row.base_url, headers={}, models=["m"])
    code = ("import socket, sys, threading\n"
            "def refuse(*a, **k): raise SystemExit('network at import')\n"
            "socket.socket.connect = refuse\n"
            "from ziro.llm import registry\n"
            "assert registry.get_provider('ollama').gate and registry.get_provider('deepseek').gate\n"
            "assert threading.active_count() == 1 and 'httpx' not in sys.modules\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                          env={**os.environ, "ZIRO_HOME": str(home)})
    assert done.returncode == 0, done.stderr
