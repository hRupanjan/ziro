import importlib
from typing import Any

import pytest
import yaml


def test_load_agent_config_returns_system_prompt(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config_data = {"system_prompt": "You are a pirate. Respond only in pirate speak."}
    (tmp_path / "agent_config.yaml").write_text(yaml.dump(config_data))

    import ziro.core.config as config
    importlib.reload(config)
    result = config.load_agent_config()

    assert result["system_prompt"] == "You are a pirate. Respond only in pirate speak."


def test_load_agent_config_missing_file_returns_empty(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    import ziro.core.config as config
    importlib.reload(config)
    result = config.load_agent_config()

    assert result == {}


def test_load_agent_config_missing_key_returns_empty_string(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "agent_config.yaml").write_text(yaml.dump({"other_key": "value"}))

    import ziro.core.config as config
    importlib.reload(config)
    result = config.load_agent_config()

    assert result.get("system_prompt", "") == ""


@pytest.fixture(autouse=True)
def _reset_catalog(monkeypatch):
    """Every test below builds a real adapter; never hit the network for the
    OpenRouter model catalog — each test seeds what it needs."""
    import ziro.llm.providers.openrouter.catalog as catalog

    monkeypatch.setattr(catalog, "_CATALOG", {})


def test_get_llm_returns_openrouter_adapter():
    import ziro.core.config as config
    from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter

    llm = config.get_llm("some/model")
    assert isinstance(llm, OpenrouterAdapter)
    assert llm.model == "some/model"


def test_get_llm_sets_max_tokens_when_supported(monkeypatch):
    import ziro.core.config as config
    import ziro.llm.providers.openrouter.catalog as catalog
    from ziro.llm.providers.openrouter.catalog import ModelSpec

    monkeypatch.setattr(
        catalog, "_CATALOG",
        {"m": ModelSpec("m", 128000, 8192, frozenset({"max_tokens"}))},
    )
    llm = config.get_llm("m", max_tokens=5000)
    assert llm.chat_model.max_tokens == 5000


def test_get_llm_drops_max_tokens_when_unsupported(monkeypatch):
    import ziro.core.config as config
    import ziro.llm.providers.openrouter.catalog as catalog
    from ziro.llm.providers.openrouter.catalog import ModelSpec

    monkeypatch.setattr(
        catalog, "_CATALOG",
        {"m": ModelSpec("m", 128000, None, frozenset({"tools"}))},
    )
    llm = config.get_llm("m", max_tokens=5000)
    assert llm.chat_model.max_tokens is None


def test_get_llm_unknown_provider_raises():
    import ziro.core.config as config

    with pytest.raises(ValueError, match="Unknown LLM provider"):
        config.get_llm("m", provider="bogus")


def test_langfuse_handler_none_when_unconfigured(monkeypatch):
    import ziro.core.config as config

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "")
    assert config.get_langfuse_handler() is None
    assert config.reset_langfuse_handler() is None


def test_langfuse_creds_resolve_dynamically_at_call_time(monkeypatch):
    """The bug: LANGFUSE_* used to be frozen at import time, so /settings adding
    or rotating keys mid-session had no live effect. The fix reads os.environ
    at call time (mirrors get_api_key()) — verify with the internal helper +
    a stubbed langfuse module so this stays network-free."""
    import sys
    import types

    import ziro.core.config as config

    seen: dict[str, Any] = {}

    class _FakeLangfuse:
        def __init__(self, **kw: Any) -> None:
            seen["init"] = kw

    class _FakeHandler:
        def __init__(self, **kw: Any) -> None:
            seen["handler"] = kw

    fake_langfuse = types.ModuleType("langfuse")
    fake_langfuse.Langfuse = _FakeLangfuse  # type: ignore[attr-defined]
    fake_langchain = types.ModuleType("langfuse.langchain")
    fake_langchain.CallbackHandler = _FakeHandler  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "langfuse", fake_langfuse)
    monkeypatch.setitem(sys.modules, "langfuse.langchain", fake_langchain)

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-live")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-live")
    monkeypatch.setenv("LANGFUSE_HOST", "https://example.test")

    assert config._resolve_langfuse_creds() == (
        "pk-live", "sk-live", "https://example.test",
    )
    handler = config.get_langfuse_handler()
    assert isinstance(handler, _FakeHandler)
    assert seen["init"] == {
        "public_key": "pk-live", "secret_key": "sk-live", "host": "https://example.test",
    }

    # Rotate mid-"session" — no reload(), no restart — the very next call picks it up.
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-rotated")
    config.get_langfuse_handler()
    assert seen["init"]["public_key"] == "pk-rotated"


def test_get_agent_llm_uses_profile_retry_config():
    import ziro.core.config as config
    from ziro.compaction.models import CompactionConfig
    from ziro.core.retry import RetryConfig

    class _Prof:
        model = "m"
        reasoning_effort = None
        provider = None

        def load_compaction_config(self):
            return CompactionConfig()

        def load_retry_config(self):
            return RetryConfig(max_attempts=1)

    llm = config.get_agent_llm(_Prof())
    assert llm.runnable is llm.chat_model  # max_attempts=1 → apply_retry is identity


def test_env_accessors_re_read_environment(monkeypatch):
    from ziro.core import config

    monkeypatch.setenv("OPENROUTER_MODEL", "test/model-x")
    monkeypatch.setenv("OPENROUTER_REASONING_EFFORT", "low")
    monkeypatch.setenv("DATABASE_URL", "postgresql://x/y")

    assert config.get_default_model() == "test/model-x"
    assert config.get_reasoning_effort_default() == "low"
    assert config.get_database_url() == "postgresql://x/y"
    assert config.use_production() is True

    monkeypatch.delenv("DATABASE_URL")
    assert config.use_production() is bool(config.DATABASE_URL)  # falls back to frozen default


def test_get_default_provider_env_and_fallback(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("ZIRO_LLM_PROVIDER", raising=False)
    assert config.get_default_provider() == "openrouter"
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "anthropic")
    assert config.get_default_provider() == "anthropic"
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "bogus")
    assert config.get_default_provider() == "openrouter"  # unknown degrades


def test_get_default_model_is_provider_aware(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    assert config.get_default_model("openrouter") == "google/gemini-2.5-flash-lite"
    assert config.get_default_model("anthropic") == "claude-sonnet-5"
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-opus-4-8")
    assert config.get_default_model("anthropic") == "claude-opus-4-8"
    # no-arg follows the default provider
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "anthropic")
    assert config.get_default_model() == "claude-opus-4-8"


def test_reasoning_effort_ziro_wins_openrouter_fallback(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("ZIRO_REASONING_EFFORT", raising=False)
    monkeypatch.setenv("OPENROUTER_REASONING_EFFORT", "low")
    assert config.get_reasoning_effort_default() == "low"  # legacy fallback
    monkeypatch.setenv("ZIRO_REASONING_EFFORT", "high")
    assert config.get_reasoning_effort_default() == "high"  # new name wins


def test_retry_config_ziro_wins_openrouter_fallback(monkeypatch):
    import ziro.core.config as config

    monkeypatch.setenv("OPENROUTER_MAX_RETRIES", "7")
    assert config.load_retry_config().max_attempts == 7  # legacy fallback
    monkeypatch.setenv("ZIRO_MAX_RETRIES", "2")
    assert config.load_retry_config().max_attempts == 2  # new name wins



def test_get_summary_llm_resolves_tier_token(monkeypatch):
    import ziro.core.config as config
    from ziro.compaction.models import CompactionConfig

    monkeypatch.setenv("OPENROUTER_FAST_EXECUTION_MODEL", "cheap/summarizer")
    captured = {}

    def _fake_build_adapter(provider, **kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("ziro.llm.registry.build_adapter", _fake_build_adapter)
    cfg = CompactionConfig(summary_model="${FAST_EXECUTION_MODEL}")
    config.get_summary_llm(cfg, provider="openrouter")
    assert captured["model"] == "cheap/summarizer"


def test_get_reflection_llm_resolves_tier_token(monkeypatch):
    import ziro.core.config as config
    from ziro.memory.models import MemoryConfig

    monkeypatch.setenv("ANTHROPIC_FAST_EXECUTION_MODEL", "claude-cheap")
    captured = {}

    def _fake_build_adapter(provider, **kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("ziro.llm.registry.build_adapter", _fake_build_adapter)
    cfg = MemoryConfig(reflect_model="${FAST_EXECUTION_MODEL}")
    config.get_reflection_llm(cfg, provider="anthropic")
    assert captured["model"] == "claude-cheap"


def test_get_summary_llm_literal_model_passes_through(monkeypatch):
    import ziro.core.config as config
    from ziro.compaction.models import CompactionConfig

    captured = {}
    monkeypatch.setattr(
        "ziro.llm.registry.build_adapter",
        lambda provider, **kwargs: captured.update(kwargs) or object(),
    )
    cfg = CompactionConfig(summary_model="literal/id")
    config.get_summary_llm(cfg, provider="openrouter")
    assert captured["model"] == "literal/id"



def test_get_summary_llm_resolves_tier_token(monkeypatch):
    import ziro.core.config as config
    from ziro.compaction.models import CompactionConfig

    monkeypatch.setenv("OPENROUTER_FAST_EXECUTION_MODEL", "cheap/summarizer")
    captured = {}

    def _fake_build_adapter(provider, **kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("ziro.llm.registry.build_adapter", _fake_build_adapter)
    cfg = CompactionConfig(summary_model="${FAST_EXECUTION_MODEL}")
    config.get_summary_llm(cfg, provider="openrouter")
    assert captured["model"] == "cheap/summarizer"


def test_get_reflection_llm_resolves_tier_token(monkeypatch):
    import ziro.core.config as config
    from ziro.memory.models import MemoryConfig

    monkeypatch.setenv("ANTHROPIC_FAST_EXECUTION_MODEL", "claude-cheap")
    captured = {}

    def _fake_build_adapter(provider, **kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("ziro.llm.registry.build_adapter", _fake_build_adapter)
    cfg = MemoryConfig(reflect_model="${FAST_EXECUTION_MODEL}")
    config.get_reflection_llm(cfg, provider="anthropic")
    assert captured["model"] == "claude-cheap"


def test_get_summary_llm_literal_model_passes_through(monkeypatch):
    import ziro.core.config as config
    from ziro.compaction.models import CompactionConfig

    captured = {}
    monkeypatch.setattr(
        "ziro.llm.registry.build_adapter",
        lambda provider, **kwargs: captured.update(kwargs) or object(),
    )
    cfg = CompactionConfig(summary_model="literal/id")
    config.get_summary_llm(cfg, provider="openrouter")
    assert captured["model"] == "literal/id"
