"""Dynamic custom-provider loading + registration (Task 4): user-defined
providers from ``~/.ziro/custom_providers.json`` become real ``ProviderSpec``
entries reusing the native OpenAI/Anthropic adapters."""

from __future__ import annotations

import json
from pathlib import Path

import ziro.llm.custom as custom

# Force ziro.llm.registry's module-level `register_custom_providers(_PROVIDERS)`
# to run HERE, at collection time, before any test's monkeypatch touches
# custom.CUSTOM_PROVIDERS_FILE. Otherwise, if this test module is the first to
# import ziro.llm.registry (e.g. run in isolation or under -k), the import
# would happen mid-test with CUSTOM_PROVIDERS_FILE already patched to a fake
# "acme" provider, permanently baking "acme" into the real, process-global
# ziro.llm.registry._PROVIDERS dict (monkeypatch only restores the attribute
# *reference* at teardown, not in-place mutations of the original dict object).
import ziro.llm.registry as registry


def _write(tmp: Path, data: dict) -> Path:
    f = tmp / "custom_providers.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    return f


def test_load_and_register(tmp_path, monkeypatch):
    f = _write(
        tmp_path,
        {
            "acme": {
                "style": "openai",
                "base_url": "https://api.acme/v1",
                "headers": {"X-Org": "foo"},
                "models": ["acme-lg", "acme-sm"],
            },
        },
    )
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", f)
    loaded = custom.load_custom_providers()
    assert loaded["acme"]["style"] == "openai"

    providers: dict = {}
    custom.register_custom_providers(providers)
    assert "acme" in providers
    assert providers["acme"].name == "acme"
    assert providers["acme"].capabilities.list_models() == ["acme-lg", "acme-sm"]


class _Resp:
    def __init__(self, ids: list[str]) -> None:
        self._ids = ids

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return {"data": [{"id": i} for i in self._ids]}


def _register_one(tmp_path, monkeypatch, cfg: dict) -> object:
    f = _write(tmp_path, {"acme": cfg})
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", f)
    # Isolate the per-label model cache from the real ~/.ziro data dir.
    monkeypatch.setattr(custom, "resolve_user_data_dir", lambda: tmp_path)
    providers: dict = {}
    custom.register_custom_providers(providers)
    return providers["acme"].capabilities


def test_list_models_live_fetch_openai_style(tmp_path, monkeypatch):
    """A configured openai-style custom provider fetches {base_url}/models with a
    Bearer key and uses the fetched (sorted) ids, not the typed fallback."""
    monkeypatch.setenv("ACME_API_KEY", "sk-acme")
    captured: dict = {}

    def fake_get(url, headers=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        return _Resp(["live-b", "live-a"])

    import httpx

    monkeypatch.setattr(httpx, "get", fake_get)
    caps = _register_one(
        tmp_path, monkeypatch,
        {"style": "openai", "base_url": "https://api.acme/v1", "headers": {"X-Org": "foo"},
         "models": ["typed-only"]},
    )
    assert caps.list_models() == ["live-a", "live-b"]  # fetched, sorted
    assert captured["url"] == "https://api.acme/v1/models"
    assert captured["headers"]["Authorization"] == "Bearer sk-acme"
    assert captured["headers"]["X-Org"] == "foo"  # user extra_headers merged in


def test_list_models_anthropic_style_url(tmp_path, monkeypatch):
    """Anthropic-style probes {base_url}/v1/models with x-api-key."""
    monkeypatch.setenv("ACME_API_KEY", "sk-acme")
    captured: dict = {}

    def fake_get(url, headers=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        return _Resp(["claude-x"])

    import httpx

    monkeypatch.setattr(httpx, "get", fake_get)
    caps = _register_one(
        tmp_path, monkeypatch,
        {"style": "anthropic", "base_url": "https://api.acme", "headers": {},
         "models": ["typed"]},
    )
    assert caps.list_models() == ["claude-x"]
    assert captured["url"] == "https://api.acme/v1/models"
    assert captured["headers"]["x-api-key"] == "sk-acme"


def test_list_models_falls_back_without_key(tmp_path, monkeypatch):
    """No key -> no probe -> the typed list is used (deterministic, no network)."""
    monkeypatch.delenv("ACME_API_KEY", raising=False)
    caps = _register_one(
        tmp_path, monkeypatch,
        {"style": "openai", "base_url": "https://api.acme/v1", "headers": {},
         "models": ["acme-lg", "acme-sm"]},
    )
    assert caps.list_models() == ["acme-lg", "acme-sm"]


def test_list_models_falls_back_on_fetch_error(tmp_path, monkeypatch):
    """A key is set but the endpoint errors -> fall back to the typed list."""
    monkeypatch.setenv("ACME_API_KEY", "sk-acme")

    def boom(url, headers=None, timeout=None):
        raise RuntimeError("network down")

    import httpx

    monkeypatch.setattr(httpx, "get", boom)
    caps = _register_one(
        tmp_path, monkeypatch,
        {"style": "openai", "base_url": "https://api.acme/v1", "headers": {},
         "models": ["acme-lg"]},
    )
    assert caps.list_models() == ["acme-lg"]


def test_custom_connection_reads_env(tmp_path, monkeypatch):
    _write(
        tmp_path,
        {
            "acme": {
                "style": "openai",
                "base_url": "https://api.acme/v1",
                "headers": {},
                "models": ["acme-lg"],
            }
        },
    )
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", tmp_path / "custom_providers.json")
    monkeypatch.setenv("ACME_API_KEY", "sk-acme")
    providers: dict = {}
    custom.register_custom_providers(providers)
    conn = providers["acme"].connection.resolve()
    assert conn.api_key == "sk-acme"
    assert conn.base_url == "https://api.acme/v1"


def test_malformed_file_is_empty(tmp_path, monkeypatch):
    f = tmp_path / "custom_providers.json"
    f.write_text("{ not json", encoding="utf-8")
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", f)
    assert custom.load_custom_providers() == {}


def test_collision_with_builtin_skipped(tmp_path, monkeypatch):
    _write(
        tmp_path,
        {"openrouter": {"style": "openai", "base_url": "x", "headers": {}, "models": ["m"]}},
    )
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", tmp_path / "custom_providers.json")
    providers = {"openrouter": object()}  # pretend built-in present
    custom.register_custom_providers(providers)
    assert providers["openrouter"].__class__ is object  # not overwritten


def test_registry_picks_up_custom_provider(tmp_path, monkeypatch):
    """End-to-end: a custom label in custom_providers.json is visible through
    the real registry (available_providers/get_provider), not just via a bare
    ``{}`` dict passed straight to register_custom_providers."""
    _write(
        tmp_path,
        {"acme": {"style": "openai", "base_url": "https://api.acme/v1", "headers": {}, "models": ["acme-lg"]}},
    )
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", tmp_path / "custom_providers.json")

    # Reference to the REAL dict object (imported at module load, above, before
    # any monkeypatch ran) — guaranteed clean of "acme". Defensive pop in
    # `finally` below guards against leaking into it even if that invariant is
    # ever broken (e.g. by a future edit), regardless of assertion outcome.
    real_providers = registry._PROVIDERS
    try:
        fresh: dict = {
            "openrouter": real_providers["openrouter"],
            "anthropic": real_providers["anthropic"],
            "openai": real_providers["openai"],
        }
        custom.register_custom_providers(fresh)
        monkeypatch.setattr(registry, "_PROVIDERS", fresh)
        assert "acme" in registry.available_providers()
        assert registry.get_provider("acme").name == "acme"
    finally:
        real_providers.pop("acme", None)
