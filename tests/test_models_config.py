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
