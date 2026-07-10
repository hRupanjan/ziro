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


def test_notification_fires_for_each_distinct_payload(monkeypatch):
    """Same kind+reason (the templated ASK_USER_QUESTION reason is constant
    across all clarifying-question interrupts) but different payloads are
    genuinely distinct requests — both must notify, not dedupe to one."""
    import ziro.graph.interrupts as I
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig, HookSpec
    from ziro.graph.interrupts import InterruptRequest, InterruptKind

    fired = []

    def note(ctx):
        fired.append((ctx.tool_result or {}).get("kind"))
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_notif2", note)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="n", event=HookEvent.notification, python=f"{__name__}:_note_notif2"),
    ])))
    I.set_interrupt_hook_runner(runner)
    monkeypatch.setattr(I, "interrupt", lambda payload: {"action": "answered", "source": "human"})

    req1 = InterruptRequest(
        kind=InterruptKind.ASK_USER_QUESTION,
        reason="Agent needs clarification",
        payload={"questions": [{"header": "Format", "question": "CSV or JSON?"}]},
    )
    req2 = InterruptRequest(
        kind=InterruptKind.ASK_USER_QUESTION,
        reason="Agent needs clarification",
        payload={"questions": [{"header": "Region", "question": "US or EU?"}]},
    )
    I.raise_interrupt(req1)
    I.raise_interrupt(req2)

    assert len(fired) == 2  # distinct payloads → both notify, not deduped
    assert fired == ["ask_user_question", "ask_user_question"]
    I.set_interrupt_hook_runner(None)  # cleanup


def test_notification_dedupes_identical_repeated_payload(monkeypatch):
    """A genuinely repeated identical request (same kind+reason+payload, as
    happens on a resume-rerun) still fires exactly once."""
    import ziro.graph.interrupts as I
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig, HookSpec
    from ziro.graph.interrupts import InterruptRequest, InterruptKind

    fired = []

    def note(ctx):
        fired.append((ctx.tool_result or {}).get("kind"))
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_notif3", note)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="n", event=HookEvent.notification, python=f"{__name__}:_note_notif3"),
    ])))
    I.set_interrupt_hook_runner(runner)
    monkeypatch.setattr(I, "interrupt", lambda payload: {"action": "allow", "source": "human"})

    req = InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION,
        reason="Approve tool call: run_shell",
        payload={"tool": "run_shell", "args": {"command": "ls"}},
    )
    I.raise_interrupt(req)
    I.raise_interrupt(req)
    I.raise_interrupt(req)

    assert len(fired) == 1  # identical payload repeated → dedupe still collapses to one
    I.set_interrupt_hook_runner(None)  # cleanup
