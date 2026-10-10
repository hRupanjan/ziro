"""Phase 2 — TUI event path for background subagents. See
docs/superpowers/plans/2026-07-24-background-subagents.md (Tasks 7-8)."""

from __future__ import annotations

from ziro_cli.tui.app import ZiroTUI
from ziro_cli.tui.messages import SubagentDone
from ziro_cli.tui.widgets import TranscriptLog
from ziro.subagents.models import SpawnPolicy

from tests.test_tui import _FakeRunner


def _runner_with(policy: SpawnPolicy) -> _FakeRunner:
    r = _FakeRunner()
    # Attach the policy loader the handler reads (additive on the dataclass instance).
    r.profile.load_subagent_policy = lambda: policy  # type: ignore[attr-defined]
    return r


def _spy_writes(monkeypatch, app) -> list:
    writes: list = []
    log = app.query_one(TranscriptLog)
    def _write(*a: object, **k: object) -> TranscriptLog:
        writes.append(str(a[0]) if a else "")
        return log

    monkeypatch.setattr(log, "write", _write)
    return writes


async def test_busy_queues_then_drains():
    r = _runner_with(SpawnPolicy(background="always"))
    app = ZiroTUI(r)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True
        app.post_message(SubagentDone(run_id="r1", agent_id="scout", status="completed"))
        await pilot.pause()
        assert len(app._pending_subagent_events) == 1  # queued, not delivered
        app._busy = False
        app._drain_subagent_events()
        await pilot.pause()
        assert app._pending_subagent_events == []


async def test_idle_notifies_without_reinvoke(monkeypatch):
    r = _runner_with(SpawnPolicy(background="always", auto_reinvoke=False))
    app = ZiroTUI(r)
    async with app.run_test() as pilot:
        await pilot.pause()
        writes = _spy_writes(monkeypatch, app)
        app._busy = False
        app.post_message(SubagentDone(run_id="r1", agent_id="scout", status="completed"))
        await pilot.pause()
        assert any("scout" in w and "finished" in w for w in writes)
        assert r.runs == []  # notice only — no event-driven turn


async def test_auto_reinvoke_injects_turn():
    r = _runner_with(SpawnPolicy(background="always", auto_reinvoke=True))
    app = ZiroTUI(r)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = False
        app.post_message(SubagentDone(run_id="r1", agent_id="scout", status="completed"))
        await pilot.pause()
        await pilot.pause()  # let the injected _drive worker run
        assert len(r.runs) == 1  # a real turn was injected


async def test_notify_off_is_silent(monkeypatch):
    r = _runner_with(SpawnPolicy(background="always", notify_on_completion=False))
    app = ZiroTUI(r)
    async with app.run_test() as pilot:
        await pilot.pause()
        writes = _spy_writes(monkeypatch, app)
        app._busy = False
        app.post_message(SubagentDone(run_id="r1", agent_id="scout", status="completed"))
        await pilot.pause()
        assert writes == []   # poll-only: nothing surfaced
        assert r.runs == []
