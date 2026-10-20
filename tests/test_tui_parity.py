"""TUI / -p parity (docs/planning/31).

A -p run is a TUI session with no human at the keyboard: same tool surface
(MCP awaited before the turn in both), same background semantics (subagents and
shells detach and escalate; finished subagents drive the same auto_reinvoke
turn), same trusted plugins. Only an `ask` differs: no human, so it is denied.
"""

from __future__ import annotations

import asyncio
import types

from ziro.runtime.runner import (
    TurnResult,
    TurnRunner,
    _drain_background,
    subagent_done_notice,
)


def _stub(**attrs) -> TurnRunner:
    r = object.__new__(TurnRunner)
    for k, v in attrs.items():
        setattr(r, k, v)
    return r


def test_plugin_trust_honored_in_tui_and_parity_runs_only():
    assert _stub(interactive=True, tui_parity=False)._plugins_headless() is False
    assert _stub(interactive=False, tui_parity=True)._plugins_headless() is False
    # An unattended queue job never consents: trusted plugins stay inert there.
    assert _stub(interactive=False, tui_parity=False)._plugins_headless() is True


def test_parity_run_gets_tui_background_semantics(monkeypatch):
    """configurable["interactive"] is what spawn_subagent/run_shell read to decide
    whether a run may detach/escalate; a parity -p run must read True."""
    import ziro.runtime.runner as R

    monkeypatch.setattr(R, "get_langfuse_handler", lambda: None)
    base = dict(thread_id="t", user_id="u", flavour=None, active_provider="openrouter",
                plugin_gate=None, _extra_callbacks=[], _mode_override=None,
                profile=types.SimpleNamespace(agent_id="coder"))
    cfg = _stub(interactive=False, tui_parity=True, **base)._build_config()
    assert cfg["configurable"]["interactive"] is True
    cfg = _stub(interactive=False, tui_parity=False, **base)._build_config()
    assert cfg["configurable"]["interactive"] is False


def test_turn_waits_for_inflight_mcp_connect():
    """Defer, don't degrade: the TUI's first turn waits for MCP like -p does."""
    async def go():
        started = asyncio.Event()

        async def connect():
            started.set()
            await asyncio.sleep(0.05)

        r = _stub(_mcp_task=asyncio.ensure_future(connect()))
        await r._await_mcp()
        assert r._mcp_task.done()

    asyncio.run(go())


def test_notice_has_no_em_dash():
    assert "—" not in subagent_done_notice("r1", "tester", "completed")


class _Policy:
    def __init__(self, auto: bool):
        self.notify_on_completion = True
        self.auto_reinvoke = auto
        self.timeout_s = 5


def _drain_runner(auto: bool, turns: list):
    async def run_turn(human, renderer):
        turns.append(human)
        return TurnResult(thread_id="t-par", agent_id="coder", reply=f"follow-up {len(turns)}")

    return _stub(
        thread_id="t-par",
        profile=types.SimpleNamespace(load_subagent_policy=lambda: _Policy(auto)),
        make_human=lambda text, attach: (text, []),
        run_turn=run_turn,
    )


def _spawn(done: list, delay: float):
    from ziro.subagents.orchestrator import _SUB_BG, BackgroundSubagent

    async def child():
        await asyncio.sleep(delay)
        return types.SimpleNamespace(agent_id="tester", status="completed")

    bg = BackgroundSubagent(child(), run_id="t-par::bg::tester::1",
                            on_done=lambda rid, aid, st: done.append((rid, aid, st)))
    _SUB_BG.setdefault("t-par", {})["sub_1"] = bg


def test_drain_runs_the_tui_auto_reinvoke_turn():
    from ziro.subagents.orchestrator import close_subagent_bg

    async def go():
        done: list = []
        turns: list = []
        _spawn(done, 0.05)
        follow = await _drain_background(_drain_runner(True, turns), done)
        close_subagent_bg("t-par")
        return follow, turns

    follow, turns = asyncio.run(go())
    assert [f.reply for f in follow] == ["follow-up 1"]
    assert turns == [subagent_done_notice("t-par::bg::tester::1", "tester", "completed")]


def test_drain_is_a_no_op_without_auto_reinvoke():
    """Without auto_reinvoke the TUI only shows a notice; -p has no next turn."""
    from ziro.subagents.orchestrator import close_subagent_bg

    async def go():
        done: list = []
        turns: list = []
        _spawn(done, 10)
        follow = await _drain_background(_drain_runner(False, turns), done)
        close_subagent_bg("t-par")
        return follow, turns

    follow, turns = asyncio.run(go())
    assert follow == [] and turns == []


def test_print_once_json_describes_every_turn_it_ran(monkeypatch):
    """Review S4 on PR #124: a cut-off first turn followed by an auto_reinvoke
    turn must still report recursion_limited (and exit 3), and keep the
    interrupts of both turns."""
    import ziro.runtime.runner as R

    first = TurnResult(thread_id="t", agent_id="coder", reply="cut", recursion_limited=True,
                       interrupted=True, interrupts=[{"kind": "tool_permission", "action": "deny"}])
    second = TurnResult(thread_id="t", agent_id="coder", reply="follow")

    class _Runner:
        def __init__(self, *a, **k):
            self.thread_id = "t"
            self._subagent_done_sink = None

        def session(self):
            runner = self

            class _Ctx:
                async def __aenter__(self):
                    return runner

                async def __aexit__(self, *exc):
                    return False

            return _Ctx()

        def make_human(self, text, attach, *, outside_media=False):
            return text, []

        async def run_turn(self, human, renderer):
            return first

        async def display_reply(self, res):
            return res.reply.upper()

    async def drain(runner, done):
        return [second]

    monkeypatch.setattr(R, "TurnRunner", _Runner)
    monkeypatch.setattr(R, "_drain_background", drain)
    monkeypatch.setattr(R, "_resolve_headless_mode", lambda a, m: None)
    out = asyncio.run(R.print_once(user_id="u", message="go", thread_id="t", agent="coder", attach=None))
    assert out["recursion_limited"] is True and out["interrupted"] is True
    assert out["interrupts"] == [{"kind": "tool_permission", "action": "deny"}]
    assert out["reply"] == "cut\n\nfollow"
    assert out["display_reply"] == "CUT\n\nFOLLOW"  # MessageDisplay: -p prints this, --json keeps reply too
