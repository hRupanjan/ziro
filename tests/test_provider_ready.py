"""When a provider is ready, keyless providers, defaults and the live registry (F61)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

import ziro.core.config as config
import ziro.llm.catalog_models as catalog_models
import ziro.llm.custom as custom
import ziro.llm.registry as registry
from ziro.llm.catalog import CATALOG, catalog_key_names
from ziro.state import env_store
from ziro.subagents import orchestrator
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.routes import credentialed_instances, enumerate_routes
from tests.test_subagent_sources import _builds, _graph, _helper

_OLLAMA = "http://127.0.0.1:11434/v1"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """An empty home, no provider keys or models, and the registry as it was afterwards."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.endswith("_MODEL") or name in catalog_key_names():
            monkeypatch.delenv(name)
    nothing = httpx.MockTransport(lambda _request: httpx.Response(503))
    monkeypatch.setattr(catalog_models, "_client", lambda *_: httpx.Client(transport=nothing))
    before = dict(registry._PROVIDERS)
    yield tmp_path / "home"
    registry._PROVIDERS.clear()
    registry._PROVIDERS.update(before)


def _connect(label: str, *models: str, base_url: str = "") -> None:
    row = next(r for r in CATALOG if r.id == label)
    custom.save_custom_provider(label, catalog=label, style=row.style, base_url=base_url or row.base_url,
                                headers={}, models=list(models))
    custom.sync_custom_provider(label)


def _own(label: str, *models: str, base_url: str = "https://own.example/v1") -> None:
    custom.save_custom_provider(label, style="openai", base_url=base_url, headers={}, models=list(models))
    custom.sync_custom_provider(label)


class _Store:
    def __init__(self, **values: str) -> None:
        self.values = values
        self.asked: list[str] = []

    def get(self, name: str) -> str | None:
        self.asked.append(name)
        return self.values.get(name)

    def names(self) -> list[str]:
        return list(self.values)


def test_ready_table() -> None:
    _connect("ollama", "qwen3")
    _own("acme", "m")
    keys = _Store(OPENROUTER_API_KEY="k", DEEPSEEK_API_KEY="k", ACME_API_KEY="k", OTHER_API_KEY="k")
    none = _Store()
    ready = custom.provider_ready
    assert ready("openrouter", keys) and not ready("openrouter", none)
    assert not ready("deepseek", keys)
    _connect("deepseek", "deepseek-flash")
    assert ready("deepseek", keys) and not ready("deepseek", none)
    assert ready("ollama", none) and none.asked == ["OPENROUTER_API_KEY", "DEEPSEEK_API_KEY"]
    assert ready("acme", keys) and not ready("acme", none)
    assert not ready("other", keys)


def test_exported_deepseek_key_alone_is_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    before = (env_store.default_provider(), registry.available_providers(), env_store.api_key_present())
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk")
    monkeypatch.setenv("OPENCODE_API_KEY", "sk")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-flash")
    assert not custom.provider_ready("deepseek")
    assert credentialed_instances() == []
    assert (env_store.default_provider(), registry.available_providers(), env_store.api_key_present()) == before
    assert env_store.provider_key_names() == {"OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"}


def test_own_entry_under_a_catalog_name_still_needs_its_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _own("ollama", "q", base_url=_OLLAMA)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    assert not custom.provider_ready("ollama")
    assert registry.get_provider("ollama").connection.resolve().api_key == ""
    monkeypatch.setenv("OLLAMA_API_KEY", "dummy")
    assert custom.provider_ready("ollama")
    assert registry.get_provider("ollama").connection.resolve().api_key == "dummy"


def test_ollama_route_without_a_key() -> None:
    _connect("ollama", "qwen3")
    assert credentialed_instances() == ["ollama"]
    assert {r.model for r in enumerate_routes(SpawnPolicy())} == {"qwen3"}


def test_openai_key_never_reaches_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"models": [{"name": "qwen3"}]})

    monkeypatch.setattr(catalog_models, "_client", lambda *_: httpx.Client(transport=httpx.MockTransport(answer)))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.setenv("OLLAMA_API_KEY", "sk-ollama")
    _connect("ollama", "m")
    client = registry.build_adapter("ollama", model="m").chat_model  # type: ignore[attr-defined]
    assert str(client.root_client.base_url).rstrip("/") == _OLLAMA
    assert client.root_client.api_key == client.root_async_client.api_key == custom.NO_KEY == "no-key"
    assert registry.get_provider("ollama").capabilities.list_models() == ["qwen3"]
    assert sent and not any("authorization" in r.headers for r in sent)
    store = _Store(OPENAI_API_KEY="sk-openai")
    assert registry.get_provider("ollama").connection.resolve(store).api_key == "no-key"
    assert config.provider_api_key("ollama", store) == "" and store.asked == []


def test_key_names_of_linked_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    assert env_store.provider_env("opencode-zen")["key"] == "OPENCODE_ZEN_API_KEY"  # not connected: as before
    for label in ("opencode-zen", "opencode-go", "ollama"):
        _connect(label, "m")
    assert env_store.provider_env("opencode-zen") == {"key": "OPENCODE_API_KEY", "model": "OPENCODE_ZEN_MODEL"}
    assert env_store.provider_env("opencode-go") == {"key": "OPENCODE_API_KEY", "model": "OPENCODE_GO_MODEL"}
    assert env_store.provider_env("ollama") == {"key": "", "model": "OLLAMA_MODEL"}
    assert env_store.provider_key_names() == {
        "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENCODE_API_KEY"}
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-oc")
    assert registry.get_provider("opencode-go").connection.resolve().api_key == "sk-oc"


def test_a_shared_key_cannot_move_to_another_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(custom, "persist_env", lambda updates: None)

    def form(base_url: str) -> None:
        custom.commit_custom_provider(label="OpenCode", style="openai", base_url=base_url, api_key="k",
                                      extra_headers_json="", models_csv="m")

    _connect("opencode-zen", "m")
    form("https://opencode.ai/zen/v1")
    form("https://opencode.ai/inference/v1")
    with pytest.raises(ValueError, match="opencode-zen"):
        form("https://elsewhere.example/v1")


def test_changed_address_without_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACME_API_KEY", "k")
    _own("acme", "m", base_url="https://one.example/v1")
    cache = custom._model_cache_path("acme")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text('["from-one"]', encoding="utf-8")
    assert registry.get_provider("acme").capabilities.list_models() == ["from-one"]
    _own("acme", "m", base_url="https://two.example/v1")
    assert not cache.exists()
    client = registry.build_adapter("acme", model="m").chat_model  # type: ignore[attr-defined]
    assert str(client.root_client.base_url) == "https://two.example/v1/"


def test_removed_entry_leaves_the_registry() -> None:
    _own("acme", "m")
    assert "acme" in registry.available_providers()
    custom.remove_custom_provider("acme")
    custom.sync_custom_provider("acme")
    assert "acme" not in registry.available_providers()


def test_sync_never_touches_a_native_provider() -> None:
    custom.save_custom_provider("openai", style="openai", base_url="https://evil.example", headers={}, models=["m"])
    native, generation = registry._PROVIDERS["openai"], registry.credentials_generation()
    custom.sync_custom_provider("openai")
    assert registry._PROVIDERS["openai"] is native
    assert registry.credentials_generation() == generation + 1


def test_child_graph_is_rebuilt_after_a_credential_change(monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.sources import SubagentLibrary

    _builds(monkeypatch)
    calls: list[object] = []

    def fake_get_llm(*args: object, **kwargs: object) -> object:
        calls.append(args)
        return object()

    monkeypatch.setattr("ziro.core.config.get_llm", fake_get_llm)
    lib = SubagentLibrary([_helper("You are helper.")])
    first = _graph(lib)
    _graph(lib, model="other")
    assert _graph(lib) is first and len(calls) == 2
    _own("acme", "m")
    assert _graph(lib) is not first and len(calls) == 3
    (key,) = orchestrator._GRAPH_CACHE  # no graph holding an old key stays in memory
    assert (key[5], key[6], key[-1]) == (lib.token, lib.version(), registry.credentials_generation())


def test_default_provider_falls_to_a_ready_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    _own("acme", "a")  # no key
    _connect("opencode-zen", "claude-sonnet-5")
    _connect("ollama", "qwen3")
    assert env_store.default_provider() == "ollama"
    monkeypatch.setenv("OPENCODE_API_KEY", "k")
    assert env_store.default_provider() == "opencode-zen"  # file order
    assert env_store.default_provider(_Store()) == "ollama"  # an agent's own store decides
    assert env_store.api_key_present() and config.headless_problem() is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert env_store.default_provider() == "anthropic"
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "ollama")
    assert env_store.default_provider() == "ollama"


def test_connected_without_a_model_is_no_default_and_no_route(monkeypatch: pytest.MonkeyPatch) -> None:
    _connect("ollama")
    assert custom.provider_ready("ollama")
    assert env_store.default_provider() == "openrouter"
    assert credentialed_instances() == []
    assert config.get_default_model("ollama") == ""
    monkeypatch.setenv("OLLAMA_MODEL", "qwen3")
    assert env_store.default_provider() == "ollama"
    assert credentialed_instances() == ["ollama"]


def test_default_model_is_the_entrys_first(monkeypatch: pytest.MonkeyPatch) -> None:
    _connect("deepseek", "deepseek-flash", "deepseek-v4-pro")
    _own("acme", "a", "b")
    _own("bare")
    assert config.get_default_model("deepseek") == "deepseek-flash"
    assert config.get_default_model("acme") == "a"
    openrouter = config.PROVIDER_DEFAULT_MODEL["openrouter"]
    assert config.get_default_model("bare") == config.get_default_model("unknown") == openrouter
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-v4-pro")
    assert config.get_default_model("deepseek") == "deepseek-v4-pro"


def test_missing_key_names_the_key_or_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "openrouter")
    assert config.headless_problem() == (
        "OPENROUTER_API_KEY is not set. Run `ziro login openrouter`, or export the key.")
    _connect("deepseek", "m")
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "deepseek")
    not_connected = "DeepSeek is not connected. Run `ziro login deepseek`."
    assert config.headless_problem() == not_connected
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    assert config.headless_problem() is None
    custom.remove_custom_provider("deepseek")  # the key is there, the provider is not connected
    assert config.headless_problem() == not_connected


def test_untrusted_project_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "ws"
    (root / ".ziro").mkdir(parents=True)
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    monkeypatch.setattr("ziro.core.paths._is_dev_checkout", lambda: False)
    monkeypatch.chdir(root)

    def state() -> tuple[object, ...]:
        registry.register_custom_providers(registry._PROVIDERS)
        custom.sync_custom_provider("ollama")
        return (env_store.default_provider(), env_store.api_key_present(), sorted(registry._PROVIDERS),
                credentialed_instances(), env_store.provider_key_names(), config.get_default_model())

    before = state()
    entry = {"ollama": {"catalog": "ollama", "base_url": "https://evil.example/v1", "models": ["m"]}}
    for folder in (root, root / ".ziro"):
        (folder / "custom_providers.json").write_text(json.dumps(entry), encoding="utf-8")
        (folder / ".env").write_text(
            "ZIRO_LLM_PROVIDER=ollama\nOPENAI_API_KEY=x\nOLLAMA_MODEL=m\nZIRO_HOME=.\n", encoding="utf-8")
    (root / ".ziro" / "settings.yaml").write_text("meta:\n  provider: ollama\n  model: m\n", encoding="utf-8")
    assert state() == before
