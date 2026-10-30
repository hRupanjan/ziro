"""The layered ``models.yaml`` loader (F43 phase 1): capability overrides and
``long_context_tokens``, with an untrusted project layer only narrowing."""

from __future__ import annotations

import os
from pathlib import Path

from ziro.core import config, trust
from ziro.core.config import load_models_config


def _user(text: str) -> None:
    home = Path(os.environ["ZIRO_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "models.yaml").write_text(text)


def _project(tmp_path: Path, monkeypatch, text: str, trusted: bool) -> None:
    root = tmp_path / "proj"
    (root / ".ziro").mkdir(parents=True, exist_ok=True)
    (root / ".ziro" / "models.yaml").write_text(text)
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    if trusted:
        trust.record_trust(root)


def test_no_files_gives_defaults():
    cfg = load_models_config()
    # via the module: test_retry / test_nodes reload ziro.core.config, which rebinds the class
    assert cfg == config.ModelsConfig()
    assert cfg.long_context_tokens == 200000


def test_capabilities_merge_most_specific_wins(tmp_path, monkeypatch):
    _user("capabilities: {openrouter: {a/m: {vision: true, tools: false}}}")
    _project(tmp_path, monkeypatch, "capabilities: {openrouter: {a/m: {vision: false}}}", True)
    caps = load_models_config().capabilities
    assert caps["openrouter"]["a/m"] == {"vision": False, "tools": False}


def test_untrusted_project_may_only_set_false(tmp_path, monkeypatch):
    _project(
        tmp_path,
        monkeypatch,
        "capabilities: {openrouter: {a/m: {vision: true, reasoning: false, context_length: 999}}}",
        False,
    )
    assert load_models_config().capabilities["openrouter"]["a/m"] == {"reasoning": False}


def test_untrusted_long_context_tokens_can_only_narrow(tmp_path, monkeypatch):
    _user("long_context_tokens: 300000")
    _project(tmp_path, monkeypatch, "long_context_tokens: 100000", False)
    assert load_models_config().long_context_tokens == 300000
    _project(tmp_path, monkeypatch, "long_context_tokens: 400000", False)
    assert load_models_config().long_context_tokens == 400000
    _project(tmp_path, monkeypatch, "long_context_tokens: 100000", True)
    assert load_models_config().long_context_tokens == 100000


def test_loader_skips_bad_entries_keeps_good(tmp_path, monkeypatch):
    _user(
        "long_context_tokens: big\n"
        "capabilities: {openrouter: [1], anthropic: {c: {vision: maybe, tools: true, colour: red}}}\n"
    )
    cfg = load_models_config()
    assert cfg.long_context_tokens == 200000
    assert cfg.capabilities == {"anthropic": {"c": {"tools": True}}}

    _user("tiers: [x")
    _project(tmp_path, monkeypatch, "long_context_tokens: 250000", True)
    assert load_models_config().long_context_tokens == 250000


def test_tiers_drop_unknown_tier_and_provider():
    _user(
        "tiers: {openrouter: {planning: a/b, thinking: c/d, execution: 42}, nosuch: {planning: e/f}}"
    )
    assert load_models_config().tiers == {"openrouter": {"planning": "a/b"}}


def test_malformed_user_file_falls_back(monkeypatch):
    from ziro.llm.model_tiers import resolve_tier_model_source

    monkeypatch.delenv("OPENROUTER_PLANNING_MODEL", raising=False)
    _user("tiers: [x")
    assert resolve_tier_model_source("planning", "openrouter")[1] == "default"


def test_unchanged_files_are_parsed_once(tmp_path, monkeypatch):
    """#223: tier resolution runs per subagent spawn and per route at graph
    build; an unchanged ``models.yaml`` is parsed once, an edit is picked up."""
    import yaml

    from ziro.llm.model_tiers import resolve_tier_model

    monkeypatch.delenv("OPENROUTER_PLANNING_MODEL", raising=False)
    parsed: list[str] = []
    real = yaml.safe_load
    monkeypatch.setattr(config.yaml, "safe_load", lambda s: parsed.append(s) or real(s))
    _user("tiers: {openrouter: {planning: a/one}}")
    for _ in range(3):
        assert resolve_tier_model("planning", "openrouter") == "a/one"
    assert len(parsed) == 1
    _user("tiers: {openrouter: {planning: a/two}}")  # same size, likely the same mtime tick
    assert resolve_tier_model("planning", "openrouter") == "a/two"


def test_untrusted_tier_pins_never_fetch_a_model_list(tmp_path, monkeypatch):
    """#223: an untrusted project's tier pins are ignored, so they cannot make
    Ziro fetch a provider's model list to vet them."""
    from ziro.llm import capabilities as llm_caps
    from ziro.llm.model_tiers import resolve_tier_model_source

    def no_fetch(provider=None):
        raise AssertionError("fetched a model list")

    monkeypatch.setattr(llm_caps, "list_models", no_fetch)
    monkeypatch.delenv("OPENROUTER_PLANNING_MODEL", raising=False)
    _project(tmp_path, monkeypatch, "tiers: {openrouter: {planning: p/plan}}", False)
    assert resolve_tier_model_source("planning", "openrouter")[1] == "default"


def test_cache_follows_trust_and_home(tmp_path, monkeypatch):
    """#223: the cached merge never outlives a trust change or a ``ZIRO_HOME`` switch."""
    from ziro.llm.model_tiers import resolve_tier_model_source

    monkeypatch.delenv("OPENROUTER_PLANNING_MODEL", raising=False)
    _project(tmp_path, monkeypatch, "tiers: {openrouter: {planning: p/plan}}", True)
    root = tmp_path / "proj"
    assert resolve_tier_model_source("planning", "openrouter") == ("p/plan", "config:project")
    trust.revoke_trust(root)
    assert resolve_tier_model_source("planning", "openrouter")[1] == "default"
    trust.record_trust(root)
    assert resolve_tier_model_source("planning", "openrouter") == ("p/plan", "config:project")
    monkeypatch.delenv("ZIRO_PROJECT")
    _user("tiers: {openrouter: {planning: u/one}}")
    assert resolve_tier_model_source("planning", "openrouter") == ("u/one", "config:user")
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "other-home"))
    _user("tiers: {openrouter: {planning: u/two}}")
    assert resolve_tier_model_source("planning", "openrouter") == ("u/two", "config:user")
    assert load_models_config().tier_layers == {("openrouter", "planning"): "user"}


def test_untrusted_project_cache_section_is_ignored(tmp_path, monkeypatch):
    """#210: an untrusted project can neither turn routing hints off nor back on over the user's
    ``false``; a trusted one can do both (it is the most specific layer)."""
    from ziro.llm.adapter import routing_hints_enabled

    _project(tmp_path, monkeypatch, "cache: {routing_hints: false}", False)
    assert load_models_config().cache == {} and routing_hints_enabled() is True
    _user("cache: {routing_hints: false}")
    _project(tmp_path, monkeypatch, "cache: {routing_hints: true}", False)
    assert routing_hints_enabled() is False
    _project(tmp_path, monkeypatch, "cache: {routing_hints: true}", True)
    assert routing_hints_enabled() is True
