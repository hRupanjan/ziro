"""Unit tests for UIStore — reactive defaults + assignment, no App mount needed."""
from __future__ import annotations

from ziro_cli.tui.store import UIStore


def test_store_defaults():
    s = UIStore()
    assert s.agent_name == ""
    assert s.busy is False
    assert s.turn_active is False
    assert s.startup == {}
    assert s.todos == []
    assert s.active_tools == []
    assert s.used_tokens is None
    assert s.theme == "ziro"


def test_store_assignment_sticks():
    s = UIStore()
    s.agent_name = "Researcher"
    s.busy = True
    s.todos = [{"content": "x", "status": "pending"}]
    s.used_tokens = 4096
    assert s.agent_name == "Researcher"
    assert s.busy is True
    assert s.todos == [{"content": "x", "status": "pending"}]
    assert s.used_tokens == 4096


def test_mutable_defaults_not_shared():
    """Two UIStore instances must not share the same mutable list/dict objects."""
    s1 = UIStore()
    s2 = UIStore()
    assert s1.todos is not s2.todos
    assert s1.active_tools is not s2.active_tools
    assert s1.startup is not s2.startup
    # mutating s1 must not affect s2
    s1.todos.append({"content": "y", "status": "pending"})
    assert s2.todos == []


def test_all_message_types_are_posted_in_app():
    """Every Message subclass in messages.py must appear (be posted) in app.py source.

    This is a recurrence guard: a dead message type (e.g. ThemeChanged before FIX 1
    was applied) would have been caught here. Checks source-text only — no import."""
    import re
    from pathlib import Path

    messages_src = (
        Path(__file__).parent.parent / "packages" / "ziro-cli" / "src" / "ziro_cli" / "tui" / "messages.py"
    ).read_text(encoding="utf-8")
    app_src = (
        Path(__file__).parent.parent / "packages" / "ziro-cli" / "src" / "ziro_cli" / "tui" / "app.py"
    ).read_text(encoding="utf-8")

    # Find all class names that subclass Message in messages.py
    msg_classes = re.findall(r"^class\s+(\w+)\s*\(Message\)", messages_src, re.MULTILINE)
    assert msg_classes, "no Message subclasses found in messages.py"

    missing = [name for name in msg_classes if name not in app_src]
    assert not missing, (
        f"Message type(s) defined in messages.py but never posted in app.py: {missing}. "
        "Add a self.post_message(...) call or remove the dead message class."
    )


def test_messages_carry_payload():
    from ziro_cli.tui.messages import (
        BusyChanged, SessionSwitched, StartupTicked, StateChanged,
        ThemeChanged, UsageChanged,
    )
    s = SessionSwitched(agent_name="R", agent_id="researcher",
                        model="m", thread="t", effort="medium")
    assert (s.agent_name, s.agent_id, s.model, s.thread, s.effort) == \
        ("R", "researcher", "m", "t", "medium")
    assert BusyChanged(busy=True, turn_active=True).busy is True
    assert StartupTicked(status={"ready": True}).status == {"ready": True}
    sc = StateChanged(todos=[1], active_tools=["a"], used_tokens=5)
    assert (sc.todos, sc.active_tools, sc.used_tokens) == ([1], ["a"], 5)
    assert ThemeChanged(theme="nord").theme == "nord"
    assert UsageChanged(used_tokens=9).used_tokens == 9
