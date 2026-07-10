import sys

from ziro.hooks.models import HookDecision, HookEvent


def test_spawn_context_has_runner_field():
    from ziro.subagents.orchestrator import SpawnContext
    import dataclasses

    fields = {f.name for f in dataclasses.fields(SpawnContext)}
    assert "runner" in fields  # F30: optional HookRunner slot


def test_subagent_stop_fires_via_runner(monkeypatch):
    """A runner given a subagent_stop hook fires it with the expected payload."""
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig, HookSpec, HookContext

    seen = []

    def note(ctx):
        seen.append((ctx.event.value, ctx.tool_name, (ctx.tool_result or {}).get("status")))
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_substop", note)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="ss", event=HookEvent.subagent_stop, python=f"{__name__}:_note_substop"),
    ])))
    runner.run(HookEvent.subagent_stop, HookContext(
        event=HookEvent.subagent_stop, state={}, config={"agent_id": "p"},
        tool_name="scout", tool_result={"run_id": "r1", "status": "completed"},
    ))
    assert seen == [("subagent_stop", "scout", "completed")]
