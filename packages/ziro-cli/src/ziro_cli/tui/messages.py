"""Typed Textual messages — the ONLY vocabulary that mutates the UIStore.

The App's ``on_<Message>`` handlers fold each into the store; reactive watchers on
the render widgets then repaint. Posting (App.post_message) is thread-safe, so the
graph-loop stream sink can post these via call_from_thread without touching widgets.
"""
from __future__ import annotations

from textual.message import Message


class SessionSwitched(Message):
    def __init__(self, *, agent_name: str, agent_id: str, model: str,
                 thread: str, effort: str, flavour: str = "",
                 provider: str = "") -> None:
        self.agent_name = agent_name
        self.agent_id = agent_id
        self.flavour = flavour
        self.model = model
        self.provider = provider
        self.thread = thread
        self.effort = effort
        super().__init__()


class BusyChanged(Message):
    def __init__(self, *, busy: bool, turn_active: bool) -> None:
        self.busy = busy
        self.turn_active = turn_active
        super().__init__()


class StartupTicked(Message):
    def __init__(self, *, status: dict) -> None:
        self.status = status
        super().__init__()


class StateChanged(Message):
    def __init__(self, *, todos: list, active_tools: list,
                 used_tokens: int | None) -> None:
        self.todos = todos
        self.active_tools = active_tools
        self.used_tokens = used_tokens
        super().__init__()


class UsageChanged(Message):
    def __init__(self, *, used_tokens: int | None) -> None:
        self.used_tokens = used_tokens
        super().__init__()


class ModeChanged(Message):
    """The active execution mode changed (Shift+Tab cycle)."""

    def __init__(self, *, mode: str) -> None:
        self.mode = mode
        super().__init__()


class ThemeChanged(Message):
    def __init__(self, *, theme: str) -> None:
        self.theme = theme
        super().__init__()


class PluginsChanged(Message):
    """The current thread's active-plugin list changed (not part of the graph
    stream — pushed from the plugin layer on attach/switch/toggle)."""

    def __init__(self, *, active_plugins: list) -> None:
        self.active_plugins = active_plugins
        super().__init__()


class LspChanged(Message):
    """Plugin LSP server states changed (pushed at attach, plugin refresh points
    and turn end, from the UI thread; never from the LSP thread)."""

    def __init__(self, *, servers: list[tuple[str, str]]) -> None:
        self.servers = servers
        super().__init__()


class SubagentDone(Message):
    """A background subagent finished. Posted (thread-safe) from the detached
    run's done-callback via the runner's sink; the App's handler surfaces a
    notice and, when policy allows, injects an event-driven turn."""

    def __init__(self, *, run_id: str, agent_id: str, status: str) -> None:
        self.run_id = run_id
        self.agent_id = agent_id
        self.status = status
        super().__init__()


class MonitorOutput(Message):
    """One line printed by a plugin monitor (D56). Posted thread-safe from the
    graph loop through the MonitorManager display sink."""

    def __init__(self, *, line: str) -> None:
        self.line = line
        super().__init__()
