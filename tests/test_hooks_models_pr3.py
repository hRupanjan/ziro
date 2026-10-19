import pytest

from ziro.hooks.models import (
    HONORED_VERBS, NOTIFY_ONLY, TOOL_EVENTS, HookContext, HookDecision, HookEvent,
    HookOutcome, HooksConfig, hook_context,
)


def test_new_events_and_tool_events():
    assert {e.value for e in HookEvent} >= {"subagent_start", "post_compact", "permission_request"}
    assert {e.value for e in HookEvent} >= {
        "setup", "prompt_expansion", "permission_denied", "post_tool_batch", "message_display", "task_created",
        "task_completed", "stop_failure", "instructions_loaded", "pre_model_switch", "post_model_switch"}
    assert HookEvent.permission_request in TOOL_EVENTS and HookEvent.permission_denied in TOOL_EVENTS


def test_honored_matrix_is_total_and_exact():
    assert set(HONORED_VERBS) == set(HookEvent)
    assert HONORED_VERBS[HookEvent.pre_turn] == {"allow", "deny", "interrupt", "context"}
    assert HONORED_VERBS[HookEvent.post_tool] == {"allow", "modify", "context"}
    assert HONORED_VERBS[HookEvent.permission_request] == {"allow", "deny", "modify"}
    assert NOTIFY_ONLY == {HookEvent.pre_model, HookEvent.post_model, HookEvent.post_compact,
                           HookEvent.notification, HookEvent.session_end, HookEvent.setup,
                           HookEvent.stop_failure, HookEvent.instructions_loaded}
    assert HONORED_VERBS[HookEvent.post_tool_batch] == {"allow", "deny", "interrupt", "context"}
    assert HONORED_VERBS[HookEvent.message_display] == {"allow", "modify"}
    assert HONORED_VERBS[HookEvent.pre_model_switch] == {"allow", "deny", "interrupt"}
    assert HONORED_VERBS[HookEvent.task_completed] == {"allow", "deny"}


def test_decision_and_outcome_defaults_keep_native_shape():
    d = HookDecision()
    assert (d.verb, d.context, d.notices, d.failed) == ("allow", "", [], False)
    o = HookOutcome()
    assert (o.context_text, o.notices, o.decided_by) == ("", [], "")


def test_hook_context_helper_picks_identity_and_runtime():
    sentinel = object()
    cfg = {"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "a", "provider": "openrouter",
                            "workspace": "/w", "event_channel": sentinel, "reasoning_effort": "high"}}
    ctx = hook_context(HookEvent.pre_turn, cfg, event_data={"prompt": "hi"})
    assert ctx.config == {"user_id": "u", "agent_id": "a", "thread_id": "t", "workspace": "/w"}
    assert ctx.channel is sentinel and ctx.runtime["provider"] == "openrouter"
    assert ctx.runtime["reasoning_effort"] == "high" and ctx.event_data == {"prompt": "hi"}
    assert "channel" not in ctx.model_dump() and "runtime" not in ctx.model_dump()


@pytest.mark.parametrize("conf", ["x", 5, ["a"], None])
def test_hook_context_tolerates_a_non_mapping_configurable(conf):
    ctx = hook_context(HookEvent.pre_turn, {"configurable": conf})
    assert ctx.config == {"user_id": None, "agent_id": None, "thread_id": None}


def test_hook_context_without_extras_matches_todays_subset():
    ctx = hook_context(HookEvent.subagent_stop, {"configurable": {"thread_id": "t1", "user_id": "u1",
                                                                 "agent_id": "parent", "provider": "x"}})
    assert ctx.config == {"user_id": "u1", "agent_id": "parent", "thread_id": "t1"}


def test_apply_keeps_excluded_fields():
    ch = object()
    ctx = HookContext(event=HookEvent.pre_tool, state={}, config={}, tool_args={"a": 1}, channel=ch)
    new = ctx.apply(HookDecision(verb="modify", payload={"tool_args": {"b": 2}}))
    assert new.tool_args == {"a": 1, "b": 2} and new.channel is ch


def test_cap_knob_default_and_validation():
    assert HooksConfig().max_context_chars_per_hook == 10000
    with pytest.raises(ValueError):
        HooksConfig(max_context_chars_per_hook=0)


def test_hook_context_workspace_depth_only_when_truthy_and_permission_mode():
    from ziro.modes.models import ModesConfig
    cfg = {"configurable": {"thread_id": "t", "subagent_depth": 0, "mode": "plan"}}
    ctx = hook_context(HookEvent.pre_tool, cfg, modes_config=ModesConfig())
    assert "subagent_depth" not in ctx.config and "workspace" not in ctx.config
    assert "permission_mode" in ctx.runtime
    assert hook_context(HookEvent.pre_tool, {"configurable": {"subagent_depth": 1}}).config["subagent_depth"] == 1
