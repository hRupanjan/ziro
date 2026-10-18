import types

import ziro.plugins.discovery as disc
from ziro_cli.commands.prompt_macros import make_prompt_command


class _Console:
    def __init__(self):
        self.lines = []
    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))


def _session(thread_id="t1"):
    return types.SimpleNamespace(thread_id=thread_id, pending_human=None)


def test_macro_declined_when_plugin_inactive(monkeypatch):
    monkeypatch.setattr(disc, "effective_active_ids", lambda tid, gate=None: set())
    cmd = make_prompt_command("ralph-loop:cancel", "do $ARGUMENTS", "", "cc/ralph-loop")
    s = _session()
    cmd.handler(s, "now", _Console())
    assert s.pending_human is None  # never queued a turn


def test_macro_runs_when_plugin_active(monkeypatch):
    monkeypatch.setattr(disc, "effective_active_ids", lambda tid, gate=None: {"cc/ralph-loop"})
    cmd = make_prompt_command("ralph-loop:cancel", "do $ARGUMENTS", "", "cc/ralph-loop")
    s = _session()
    cmd.handler(s, "now", _Console())
    assert s.pending_human is not None
    assert "do now" in s.pending_human.content
