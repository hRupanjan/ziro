import importlib

import pytest
import yaml


def test_load_agent_config_returns_system_prompt(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config_data = {"system_prompt": "You are a pirate. Respond only in pirate speak."}
    (tmp_path / "agent_config.yaml").write_text(yaml.dump(config_data))

    import app.core.config as config
    importlib.reload(config)
    result = config.load_agent_config()

    assert result["system_prompt"] == "You are a pirate. Respond only in pirate speak."


def test_load_agent_config_missing_file_returns_empty(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    import app.core.config as config
    importlib.reload(config)
    result = config.load_agent_config()

    assert result == {}


def test_load_agent_config_missing_key_returns_empty_string(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "agent_config.yaml").write_text(yaml.dump({"other_key": "value"}))

    import app.core.config as config
    importlib.reload(config)
    result = config.load_agent_config()

    assert result.get("system_prompt", "") == ""


@pytest.fixture(autouse=True)
def _reset_catalog(monkeypatch):
    """Every test below builds a real adapter; never hit the network for the
    OpenRouter model catalog — each test seeds what it needs."""
    import app.llm.openrouter_catalog as catalog

    monkeypatch.setattr(catalog, "_CATALOG", {})


def test_get_llm_returns_openrouter_adapter():
    import app.core.config as config
    from app.llm.openrouter_adapter import OpenrouterAdapter

    llm = config.get_llm("some/model")
    assert isinstance(llm, OpenrouterAdapter)
    assert llm.model == "some/model"


def test_get_llm_sets_max_tokens_when_supported(monkeypatch):
    import app.core.config as config
    import app.llm.openrouter_catalog as catalog
    from app.llm.openrouter_catalog import ModelSpec

    monkeypatch.setattr(
        catalog, "_CATALOG",
        {"m": ModelSpec("m", 128000, 8192, frozenset({"max_tokens"}))},
    )
    llm = config.get_llm("m", max_tokens=5000)
    assert llm.chat_model.max_tokens == 5000


def test_get_llm_drops_max_tokens_when_unsupported(monkeypatch):
    import app.core.config as config
    import app.llm.openrouter_catalog as catalog
    from app.llm.openrouter_catalog import ModelSpec

    monkeypatch.setattr(
        catalog, "_CATALOG",
        {"m": ModelSpec("m", 128000, None, frozenset({"tools"}))},
    )
    llm = config.get_llm("m", max_tokens=5000)
    assert llm.chat_model.max_tokens is None


def test_get_llm_unknown_provider_raises():
    import app.core.config as config

    with pytest.raises(ValueError, match="Unknown LLM provider"):
        config.get_llm("m", provider="bogus")


def test_get_agent_llm_uses_profile_retry_config():
    import app.core.config as config
    from app.compaction.models import CompactionConfig
    from app.core.retry import RetryConfig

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
