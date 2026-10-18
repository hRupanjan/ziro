"""The /tasks command text — lists a thread's background shells + subagents.
See docs/superpowers/plans/2026-07-24-durable-background-shells.md (Task 8)."""

from __future__ import annotations

from ziro_cli.commands.builtins import _tasks_command_text


def test_tasks_empty():
    assert "No background tasks" in _tasks_command_text("no-such-thread")


def test_tasks_lists_shells_and_subagents(monkeypatch):
    import ziro_cli.commands.builtins as B

    monkeypatch.setattr(
        "ziro.tools.shell.list_background_shells",
        lambda tid: [{"handle": "bg_1", "command": "npm run dev", "running": True, "pid": 123}],
    )
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.list_background_subagents",
        lambda tid: [{"handle": "sub_1", "run_id": "t::bg::scout::1", "status": "running"}],
    )
    text = B._tasks_command_text("t")
    assert "Background shells:" in text
    assert "bg_1" in text and "running" in text and "npm run dev" in text and "pid=123" in text
    assert "Background subagents:" in text
    assert "sub_1" in text and "scout" in text
