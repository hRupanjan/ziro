import sys

from ziro.hooks.models import HookDecision, HookEvent


def test_notification_fires_once_per_request(monkeypatch):
    import ziro.graph.interrupts as I
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig, HookSpec
    from ziro.graph.interrupts import InterruptRequest, InterruptKind

    fired = []

    def note(ctx):
        fired.append((ctx.tool_result or {}).get("kind"))
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_notif", note)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="n", event=HookEvent.notification, python=f"{__name__}:_note_notif"),
    ])))
    I.set_interrupt_hook_runner(runner)

    # Stub LangGraph interrupt() so raise_interrupt returns instead of pausing.
    monkeypatch.setattr(I, "interrupt", lambda payload: {"action": "allow", "source": "human"})

    req = InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="run shell?", payload={"tool": "run_shell"})
    I.raise_interrupt(req)
    I.raise_interrupt(req)  # simulated resume-rerun of the SAME request

    assert fired == ["tool_permission"]  # fired exactly once despite two calls
    I.set_interrupt_hook_runner(None)  # cleanup
