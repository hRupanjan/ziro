"""SpawnPolicy.model_defaults: per-subagent-type/provider model + reasoning
effort policy table (replaces the old <PROVIDER>_SUBAGENT_MODELS CSV)."""

from __future__ import annotations


def test_spawn_policy_model_defaults_empty_by_default():
    from ziro.subagents.models import SpawnPolicy

    assert SpawnPolicy().model_defaults == {}


def test_spawn_policy_parses_model_defaults():
    from ziro.subagents.models import SpawnPolicy, SubagentModelDefault

    data = {
        "model_defaults": {
            "scout": {
                "openrouter": {
                    "model": ["${EXECUTION_MODEL}", "${FAST_EXECUTION_MODEL}"],
                    "reasoning_effort": "medium",
                },
            },
            "default": {"openrouter": {"model": ["${EXECUTION_MODEL}"]}},
        },
    }
    policy = SpawnPolicy(**data)
    scout_entry = policy.model_defaults["scout"]["openrouter"]
    assert isinstance(scout_entry, SubagentModelDefault)
    assert scout_entry.model == ["${EXECUTION_MODEL}", "${FAST_EXECUTION_MODEL}"]
    assert scout_entry.reasoning_effort == "medium"
    default_entry = policy.model_defaults["default"]["openrouter"]
    assert default_entry.model == ["${EXECUTION_MODEL}"]
    assert default_entry.reasoning_effort is None


def _profile(model=None, reasoning_effort=None):
    return type("P", (), {"model": model, "reasoning_effort": reasoning_effort})()


def test_resolve_prefers_subagent_own_pin(monkeypatch):
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import resolve_subagent_run_config

    profile = _profile(model="literal/id", reasoning_effort="high")
    policy = SpawnPolicy(model_defaults={
        "scout": {"openrouter": {"model": ["${FAST_EXECUTION_MODEL}"], "reasoning_effort": "low"}},
    })
    models, effort = resolve_subagent_run_config("scout", "openrouter", profile, policy)
    assert models == ["literal/id"]
    assert effort == "high"


def test_resolve_falls_back_to_agent_specific_policy_entry(monkeypatch):
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import resolve_subagent_run_config

    monkeypatch.setenv("OPENROUTER_FAST_EXECUTION_MODEL", "cheap/model")
    profile = _profile()
    policy = SpawnPolicy(model_defaults={
        "reflector": {"openrouter": {"model": ["${FAST_EXECUTION_MODEL}"], "reasoning_effort": "low"}},
    })
    models, effort = resolve_subagent_run_config("reflector", "openrouter", profile, policy)
    assert models == ["cheap/model"]
    assert effort == "low"


def test_resolve_falls_back_to_default_policy_entry(monkeypatch):
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import resolve_subagent_run_config

    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "std/model")
    profile = _profile()
    policy = SpawnPolicy(model_defaults={"default": {"openrouter": {"model": ["${EXECUTION_MODEL}"]}}})
    models, effort = resolve_subagent_run_config("scout", "openrouter", profile, policy)
    assert models == ["std/model"]
    assert effort is None


def test_resolve_falls_back_to_tier_when_no_policy(monkeypatch):
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import resolve_subagent_run_config

    monkeypatch.delenv("OPENROUTER_EXECUTION_MODEL", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "fallback/model")
    models, effort = resolve_subagent_run_config("scout", "openrouter", _profile(), SpawnPolicy())
    assert models == ["fallback/model"]
    assert effort is None


def test_resolve_falls_through_to_default_when_agent_entry_missing_provider(monkeypatch):
    """A partial model_defaults[agent_id] (only some providers) must still
    fall through to model_defaults["default"][provider] for a provider it
    doesn't cover — not collapse straight to the tier fallback."""
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import resolve_subagent_run_config

    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "default/openrouter-model")
    profile = _profile()
    policy = SpawnPolicy(model_defaults={
        "scout": {"anthropic": {"model": ["claude-scout"], "reasoning_effort": "high"}},
        "default": {"openrouter": {"model": ["${EXECUTION_MODEL}"], "reasoning_effort": "low"}},
    })
    models, effort = resolve_subagent_run_config("scout", "openrouter", profile, policy)
    assert models == ["default/openrouter-model"]
    assert effort == "low"


def test_spawn_policy_routing_defaults_and_parse():
    from ziro.subagents.models import RoutingPolicy, SpawnPolicy

    assert SpawnPolicy().routing == RoutingPolicy(
        enabled=True, allowed_providers=[], allowed_tiers=[]
    )
    policy = SpawnPolicy.model_validate(
        {"routing": {"enabled": False, "allowed_tiers": ["fast_execution"]}}
    )
    assert policy.routing.allowed_tiers == ["fast_execution"]


def test_resolve_route_tier_and_effort_win(monkeypatch):
    from ziro.llm.model_tiers import resolve_tier_model
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import resolve_subagent_run_config

    monkeypatch.setenv("OPENROUTER_PLANNING_MODEL", "big/plan")
    profile = _profile(model="${EXECUTION_MODEL}", reasoning_effort="low")
    assert resolve_subagent_run_config(
        "scout", "openrouter", profile, SpawnPolicy(), tier="planning", effort="high"
    ) == (["big/plan"], "high")
    assert resolve_subagent_run_config("scout", "openrouter", profile, SpawnPolicy()) == (
        [resolve_tier_model("execution", "openrouter")],
        "low",
    )


def test_literal_model_id_warns_once(monkeypatch):
    from loguru import logger

    from ziro.subagents import orchestrator
    from ziro.subagents.models import SpawnPolicy

    monkeypatch.setattr(orchestrator, "_LITERAL_WARNED", set())
    seen: list[str] = []
    sink = logger.add(lambda m: seen.append(str(m)), level="WARNING")
    try:
        profile = _profile(model="openai/gpt-6")
        for _ in range(2):
            assert orchestrator.resolve_subagent_run_config(
                "scout", "openrouter", profile, SpawnPolicy()
            ) == (["openai/gpt-6"], None)
    finally:
        logger.remove(sink)
    assert sum("models.yaml" in line for line in seen) == 1
