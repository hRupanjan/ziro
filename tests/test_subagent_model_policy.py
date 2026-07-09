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
