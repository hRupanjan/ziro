"""Tests for the F30 ``session_end`` hook event.

Covers: the fire pattern (profile → hooks.yaml → HookRegistry → HookRunner,
verified through a real ``AgentProfile``), and the actual wiring in
``TurnRunner._fire_session_end`` (extracted so it can be unit-tested without a
full graph build).
"""

from __future__ import annotations

import sys

from ziro.hooks.models import HookDecision, HookEvent


def test_session_end_hook_fires(tmp_path):
    from ziro.core.agent_profiles import AgentProfile
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HookContext

    fired = []

    def note(ctx):
        fired.append(ctx.event.value)
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_end", note)

    (tmp_path / "hooks.yaml").write_text(
        "enabled: true\nhooks:\n"
        f"  - name: end\n    event: session_end\n    python: {__name__}:_note_end\n",
        encoding="utf-8",
    )
    profile = AgentProfile(agent_id="default", name="d", description="", config_dir=tmp_path)
    runner = HookRunner(HookRegistry.from_config(profile.load_hooks_config()))
    runner.run(
        HookEvent.session_end,
        HookContext(event=HookEvent.session_end, state={}, config={"agent_id": "default"}),
    )
    assert fired == ["session_end"]


def test_turn_runner_fire_session_end_wiring(tmp_path):
    """Drives the real ``TurnRunner._fire_session_end`` method (the one the
    ``session()`` context manager's ``finally`` block calls) with a genuine
    per-agent ``hooks.yaml``, so this exercises the actual fire-site wiring —
    not just the standalone HookRunner pattern covered above."""
    import ziro.runtime.runner as rr
    from ziro.core.agent_profiles import AgentProfile

    fired = []

    def note(ctx):
        fired.append(ctx.event.value)
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_wiring", note)

    (tmp_path / "hooks.yaml").write_text(
        "enabled: true\nhooks:\n"
        f"  - name: end\n    event: session_end\n    python: {__name__}:_note_wiring\n",
        encoding="utf-8",
    )

    runner = rr.TurnRunner.__new__(rr.TurnRunner)  # bypass __init__ (no build needed)
    runner.profile = AgentProfile(
        agent_id="default", name="d", description="", config_dir=tmp_path
    )

    runner._fire_session_end()

    assert fired == ["session_end"]


def test_turn_runner_fire_session_end_carries_thread_id(tmp_path):
    """Final review FIX 3: the ``session_end`` HookContext.config must include
    ``thread_id`` — the hook gate resolves the active plugin set via
    ``active_ids_from_configurable(ctx.config)``, which falls back to the
    GLOBAL default set when ``thread_id`` is absent. Without it, a plugin
    enabled/disabled only for THIS thread would fire (or not fire) its
    session_end hook based on the wrong scope."""
    import ziro.runtime.runner as rr
    from ziro.core.agent_profiles import AgentProfile

    seen_configs = []

    def note(ctx):
        seen_configs.append(ctx.config)
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_thread_id", note)

    (tmp_path / "hooks.yaml").write_text(
        "enabled: true\nhooks:\n"
        f"  - name: end\n    event: session_end\n    python: {__name__}:_note_thread_id\n",
        encoding="utf-8",
    )

    runner = rr.TurnRunner.__new__(rr.TurnRunner)
    runner.profile = AgentProfile(
        agent_id="default", name="d", description="", config_dir=tmp_path
    )
    runner.thread_id = "u1_default_abcd1234"

    runner._fire_session_end()

    assert seen_configs == [{"agent_id": "default", "thread_id": "u1_default_abcd1234"}]


def test_turn_runner_fire_session_end_never_raises(tmp_path):
    """A broken/missing profile must not blow up teardown — the fire-site wraps
    the hook call in try/except so cleanup always proceeds."""
    import ziro.runtime.runner as rr

    runner = rr.TurnRunner.__new__(rr.TurnRunner)
    runner.profile = object()  # no load_hooks_config() -> AttributeError inside

    runner._fire_session_end()  # must not raise
