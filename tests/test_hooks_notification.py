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


def test_child_build_graph_does_not_clobber_parent_interrupt_runner(monkeypatch):
    """Regression: get_child_graph (spawn_subagent) calls build_graph synchronously
    inside the parent turn's context. build_graph used to call
    set_interrupt_hook_runner(runner) unconditionally on EVERY build, so building a
    child graph overwrote the parent's already-registered runner (and reset its
    notification dedupe set) with no restore — a later parent HITL interrupt would
    then fire `notification` via the wrong (child) runner.

    build_graph(..., register_interrupt_runner=False) — what get_child_graph now
    passes — must leave the active interrupt-hook runner untouched."""
    import ziro.graph.graph as g
    import ziro.graph.interrupts as I

    sentinel = object()
    I.set_interrupt_hook_runner(sentinel)
    try:
        from ziro.core.agent_profiles import get_agent_profile
        from ziro.memory.store import get_store

        profile = get_agent_profile("default")
        with get_store() as store:
            import ziro.memory.checkpointer as cp  # noqa: F401

            try:
                # Mirrors get_child_graph's call: a bare object() llm is enough —
                # set_interrupt_hook_runner (or its absence) happens early in
                # build_graph, well before any LLM call; later wiring may fail on
                # the fake llm and is irrelevant to this assertion.
                g.build_graph(
                    object(), store, None, profile=profile,
                    register_interrupt_runner=False,
                )
            except Exception:
                pass  # only the interrupt-runner registration matters here

        # The module's active interrupt runner is still the parent's sentinel —
        # the child build must not have replaced it.
        assert I._hook_runner_var.get() is sentinel
    finally:
        I.set_interrupt_hook_runner(None)  # cleanup
