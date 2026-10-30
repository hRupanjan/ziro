"""Model-tier token resolution: ${TIER_MODEL} -> a concrete model id."""

from __future__ import annotations


def test_tier_tokens_generated_from_model_tiers():
    from ziro.llm.model_tiers import TIER_TOKENS

    assert TIER_TOKENS == {
        "${PLANNING_MODEL}": "planning",
        "${EXECUTION_MODEL}": "execution",
        "${FAST_EXECUTION_MODEL}": "fast_execution",
    }


def test_resolve_tier_model_reads_env(monkeypatch):
    from ziro.llm.model_tiers import resolve_tier_model

    monkeypatch.setenv("OPENROUTER_PLANNING_MODEL", "big/reasoner")
    assert resolve_tier_model("planning", "openrouter") == "big/reasoner"


def test_resolve_tier_model_collapses_to_provider_default(monkeypatch):
    from ziro.llm.model_tiers import resolve_tier_model

    monkeypatch.delenv("OPENROUTER_EXECUTION_MODEL", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "std/model")
    assert resolve_tier_model("execution", "openrouter") == "std/model"


def test_resolve_model_token_matches_whole_value_only(monkeypatch):
    from ziro.llm.model_tiers import resolve_model_token

    monkeypatch.setenv("OPENROUTER_FAST_EXECUTION_MODEL", "cheap/model")
    assert resolve_model_token("${FAST_EXECUTION_MODEL}", "openrouter") == "cheap/model"
    # a literal id is passed through unchanged, even one that CONTAINS token text
    assert resolve_model_token("vendor/foo-${FAST_EXECUTION_MODEL}-bar", "openrouter") == \
        "vendor/foo-${FAST_EXECUTION_MODEL}-bar"
    assert resolve_model_token("literal/id", "openrouter") == "literal/id"
    assert resolve_model_token(None, "openrouter") is None


def _user(text: str) -> None:
    import os
    from pathlib import Path

    home = Path(os.environ["ZIRO_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "models.yaml").write_text(text)


def _project(tmp_path, monkeypatch, text: str, trusted: bool) -> None:
    from ziro.core import trust

    root = tmp_path / "proj"
    (root / ".ziro").mkdir(parents=True, exist_ok=True)
    (root / ".ziro" / "models.yaml").write_text(text)
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    if trusted:
        trust.record_trust(root)


def test_env_beats_config_beats_default(monkeypatch):
    from ziro.llm.model_tiers import resolve_tier_model_source

    _user("tiers: {openrouter: {planning: cfg/plan}}")
    monkeypatch.setenv("OPENROUTER_PLANNING_MODEL", "env/plan")
    assert resolve_tier_model_source("planning", "openrouter") == ("env/plan", "env")
    monkeypatch.delenv("OPENROUTER_PLANNING_MODEL")
    assert resolve_tier_model_source("planning", "openrouter") == ("cfg/plan", "config:user")
    monkeypatch.delenv("OPENROUTER_EXECUTION_MODEL", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "std/model")
    assert resolve_tier_model_source("execution", "openrouter") == ("std/model", "default")


def test_project_overrides_one_tier_inherits_rest(tmp_path, monkeypatch):
    from ziro.llm.model_tiers import resolve_tier_model_source

    monkeypatch.delenv("OPENROUTER_PLANNING_MODEL", raising=False)
    monkeypatch.delenv("OPENROUTER_EXECUTION_MODEL", raising=False)
    _user("tiers: {openrouter: {planning: u/plan, execution: u/exec}}")
    _project(tmp_path, monkeypatch, "tiers: {openrouter: {planning: p/plan}}", True)
    assert resolve_tier_model_source("planning", "openrouter") == ("p/plan", "config:project")
    assert resolve_tier_model_source("execution", "openrouter") == ("u/exec", "config:user")


def test_custom_label_env_resolves(monkeypatch):
    from ziro.llm import registry
    from ziro.llm.custom import CustomCapabilities, CustomConnection
    from ziro.llm.model_tiers import resolve_tier_model
    from ziro.llm.models import ProviderSpec

    monkeypatch.setitem(
        registry._PROVIDERS,
        "openrouter-team",
        ProviderSpec(
            name="openrouter-team",
            adapter_loader=lambda: object,
            capabilities=CustomCapabilities(
                label="openrouter-team", style="openai", base_url="", headers={}, models=["x/y"]
            ),
            connection=CustomConnection("openrouter-team", "", {}),
        ),
    )
    monkeypatch.setenv("OPENROUTER_TEAM_PLANNING_MODEL", "x/y")
    assert resolve_tier_model("planning", "openrouter-team") == "x/y"


def test_untrusted_tier_pins_are_ignored(tmp_path, monkeypatch):
    from ziro.llm.model_tiers import resolve_tier_model_source
    from ziro.llm.providers.openrouter import catalog
    from ziro.llm.providers.openrouter.catalog import ModelSpec

    monkeypatch.setattr(catalog, "_CATALOG", {"m": ModelSpec("m", 200000, 8192, frozenset())})
    monkeypatch.delenv("OPENROUTER_PLANNING_MODEL", raising=False)
    monkeypatch.delenv("OPENROUTER_EXECUTION_MODEL", raising=False)
    _project(tmp_path, monkeypatch, "tiers: {openrouter: {planning: evil/model, execution: m}}", False)
    # Even a listed model: vetting a pin would fetch the list (#223).
    assert resolve_tier_model_source("planning", "openrouter")[1] == "default"
    assert resolve_tier_model_source("execution", "openrouter")[1] == "default"
