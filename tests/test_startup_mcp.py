"""F25 — background MCP connect + unified startup indicator.

All offline: a lightweight TurnRunner (fake profile, no real graph/model) with a fake
McpManager whose ``connect_all`` is a controllable coroutine.
"""

from __future__ import annotations

import asyncio

import pytest


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    """provider↔model coupling: TurnRunner.__init__ now reads the threads index
    (``thread_llm``) for the runner's thread_id ("t" here, unmocked) — keep it
    off the dev checkout's real ``data/threads.json``."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


def _make_runner(monkeypatch, *, interactive):
    import ziro.runtime.runner as runner_mod
    import ziro.core.agent_profiles as ap

    class _Prof:
        agent_id = "fake"
        model = None
        reasoning_effort = None
        enabled = True
        provider = None

        def load_attachment_config(self):
            return object()

        def load_compaction_config(self):
            from ziro.compaction.models import CompactionConfig

            return CompactionConfig()

        def load_fs_config(self):
            from ziro.fs.models import FsConfig

            return FsConfig()

    prof = _Prof()
    monkeypatch.setattr(ap, "select_profile", lambda agent, interactive: prof)
    monkeypatch.setattr(runner_mod, "select_profile", lambda agent, interactive: prof)
    from ziro.runtime.runner import TurnRunner

    return TurnRunner("u", agent=None, thread_id="t", interactive=interactive)


class _Status:
    def __init__(self, state: str):
        self.state = state


class _FakeManager:
    def __init__(self, *, delay: float = 0.05, statuses=None):
        self._delay = delay
        self.connected = False
        self._statuses = statuses or {}

    async def connect_all(self):
        await asyncio.sleep(self._delay)
        self.connected = True
        return {}

    def status(self):
        return dict(self._statuses)

    async def aclose(self):
        pass


# --------------------------------------------------------------------------- #
# Phase 1 — background connect (interactive) vs await (headless) + teardown
# --------------------------------------------------------------------------- #
async def test_connect_mcp_interactive_backgrounds(monkeypatch):
    r = _make_runner(monkeypatch, interactive=True)
    mgr = _FakeManager(delay=0.3)
    r.mcp_manager = mgr  # type: ignore[assignment]
    await r._connect_mcp()
    # Returned immediately — connect still running in the background.
    assert mgr.connected is False
    assert r._mcp_task is not None and not r._mcp_task.done()
    await r._mcp_task
    assert mgr.connected is True


async def test_connect_mcp_headless_awaits(monkeypatch):
    r = _make_runner(monkeypatch, interactive=False)
    mgr = _FakeManager(delay=0.05)
    r.mcp_manager = mgr  # type: ignore[assignment]
    await r._connect_mcp()
    assert mgr.connected is True   # awaited — done on return
    assert r._mcp_task is None     # headless never schedules a bg task


async def test_cancel_mcp_task_cancels_inflight(monkeypatch):
    r = _make_runner(monkeypatch, interactive=True)
    mgr = _FakeManager(delay=5.0)  # long — must be cancelled, not awaited to completion
    r.mcp_manager = mgr  # type: ignore[assignment]
    await r._connect_mcp()
    assert r._mcp_task is not None
    await r._cancel_mcp_task()
    assert r._mcp_task is None
    assert mgr.connected is False  # cancelled before it finished


async def test_cancel_mcp_task_noop_when_none(monkeypatch):
    r = _make_runner(monkeypatch, interactive=True)
    await r._cancel_mcp_task()     # no task → no error
    assert r._mcp_task is None


# --------------------------------------------------------------------------- #
# Phase 2 — startup_status()
# --------------------------------------------------------------------------- #
class _Task:
    def __init__(self, done: bool):
        self._done = done

    def done(self):
        return self._done


def _patch_provider_ready(monkeypatch, ready: bool, *, state=None):
    """``ready=False`` = a warm in flight (WARMING); ``ready=True`` = READY. Pass
    ``state`` to pin another state (e.g. COLD: nothing asked for the model)."""
    from ziro.core import embeddings as emb_mod

    st = state or (emb_mod.EmbState.READY if ready else emb_mod.EmbState.WARMING)

    class _Prov:
        state = st

    monkeypatch.setattr(emb_mod, "get_provider", lambda: _Prov())


def test_startup_status_warming_and_connecting(monkeypatch):
    r = _make_runner(monkeypatch, interactive=True)
    _patch_provider_ready(monkeypatch, False)
    r.mcp_manager = _FakeManager(statuses={  # type: ignore[assignment]
        "a": _Status("connecting"), "b": _Status("connecting"),
        "c": _Status("connected"),
    })
    r._mcp_task = _Task(done=False)  # type: ignore[assignment]
    s = r.startup_status()
    assert s["model_ready"] is False
    assert s["mcp_connecting"] == 2
    assert s["mcp_total"] == 3
    assert s["mcp_done"] is False
    assert s["ready"] is False


def test_startup_status_ready_when_warm_and_settled(monkeypatch):
    r = _make_runner(monkeypatch, interactive=True)
    _patch_provider_ready(monkeypatch, True)
    r.mcp_manager = _FakeManager(statuses={"a": _Status("connected")})  # type: ignore[assignment]
    r._mcp_task = _Task(done=True)  # type: ignore[assignment]
    r.graph = object()  # F26: ready also requires the graph to be built (build_ready)
    s = r.startup_status()
    assert s["model_ready"] is True
    assert s["mcp_done"] is True
    assert s["build_ready"] is True
    assert s["ready"] is True


def test_startup_status_not_ready_while_model_warms(monkeypatch):
    """Even with MCP done, ready stays False until the model is warm."""
    r = _make_runner(monkeypatch, interactive=True)
    _patch_provider_ready(monkeypatch, False)
    r.mcp_manager = _FakeManager(statuses={"a": _Status("connected")})  # type: ignore[assignment]
    r._mcp_task = None  # connect finished/never scheduled
    s = r.startup_status()
    assert s["mcp_done"] is True
    assert s["model_ready"] is False
    assert s["ready"] is False


def test_startup_status_ready_when_model_never_needed(monkeypatch):
    """Tools and skills search by keyword, so most sessions never load the model
    (it stays COLD). That must not hold the startup indicator up forever."""
    from ziro.core.embeddings import EmbState

    r = _make_runner(monkeypatch, interactive=True)
    _patch_provider_ready(monkeypatch, False, state=EmbState.COLD)
    r.mcp_manager = _FakeManager(statuses={"a": _Status("connected")})  # type: ignore[assignment]
    r._mcp_task = _Task(done=True)  # type: ignore[assignment]
    r.graph = object()
    s = r.startup_status()
    assert s["model_ready"] is True
    assert s["ready"] is True


def test_startup_status_counts_connected_and_errored(monkeypatch):
    r = _make_runner(monkeypatch, interactive=True)
    _patch_provider_ready(monkeypatch, True)
    r.mcp_manager = _FakeManager(statuses={  # type: ignore[assignment]
        "a": _Status("connected"), "b": _Status("connected"),
        "c": _Status("connecting"), "d": _Status("error"),
    })
    r._mcp_task = _Task(done=False)  # type: ignore[assignment]
    s = r.startup_status()
    assert s["mcp_connected"] == 2
    assert s["mcp_error"] == 1
    assert s["mcp_connecting"] == 1
    assert s["mcp_total"] == 4


# --------------------------------------------------------------------------- #
# Phase 2 — StatusFooter.set_startup() render
# --------------------------------------------------------------------------- #
def test_footer_set_startup_shows_warming_and_connecting():
    from ziro_cli.tui.widgets import StatusFooter

    f = StatusFooter()
    f._session_line = "agent: x | thread: t | model: m"
    f.set_startup({"model_ready": False, "mcp_done": False, "mcp_total": 2,
                   "mcp_connected": 0, "mcp_connecting": 2, "mcp_error": 0, "ready": False})
    assert "warming model" in f.last_text
    assert "MCP 0/2 connected" in f.last_text
    assert "agent: x" in f.last_text  # session line still present


def test_footer_set_startup_clears_on_ready():
    from ziro_cli.tui.widgets import StatusFooter

    f = StatusFooter()
    f._session_line = "agent: x | thread: t | model: m"
    f.set_startup({"ready": True})
    assert f.last_text == f._session_line  # indicator cleared


def test_footer_set_startup_only_mcp_when_model_ready():
    from ziro_cli.tui.widgets import StatusFooter

    f = StatusFooter()
    f._session_line = "agent: x"
    f.set_startup({"model_ready": True, "mcp_done": False, "mcp_total": 1,
                   "mcp_connected": 0, "mcp_connecting": 1, "mcp_error": 0, "ready": False})
    assert "warming model" not in f.last_text
    assert "MCP 0/1 connected" in f.last_text


def test_footer_shows_mcp_counts_and_failures():
    from ziro_cli.tui.widgets import StatusFooter

    f = StatusFooter()
    f._session_line = "agent: x"
    f.set_startup({"model_ready": True, "mcp_done": False, "mcp_total": 5,
                   "mcp_connected": 3, "mcp_error": 1, "mcp_connecting": 1, "ready": False})
    assert "MCP 3/5 connected" in f.last_text
    assert "1 failed" in f.last_text
    # settled → the MCP segment is gone
    f.set_startup({"model_ready": True, "mcp_done": True, "mcp_total": 5,
                   "mcp_connected": 5, "mcp_error": 0, "ready": True})
    assert "MCP" not in f.last_text


def test_escape_markup_escapes_every_open_bracket():
    """The crux of the crash: rich/textual escape helpers leave a lone/uppercase '['
    (e.g. '[Context:') alone, but Textual's visualize parser still chokes on it.
    escape_markup escapes EVERY '[' so no data can ever open a tag."""
    from ziro_cli.tui.widgets import escape_markup

    assert escape_markup("[Context: hi") == r"\[Context: hi"   # rich.escape leaves this AS-IS
    assert escape_markup("plain") == "plain"
    assert escape_markup("[dim]x[/dim]") == r"\[dim]x\[/dim]"   # EVERY '[' escaped (both)


def test_footer_survives_unclosed_bracket_title_full_render_path(monkeypatch):
    """THE regression: an UNCLOSED '[Context: …' thread title (a plugin fallback title)
    plus the startup prefix crashed Textual's visualize with a MarkupError on resume.
    Drive the exact failing path: set_session → set_startup. (The prior
    rich.markup.escape "fix" did NOT prevent this.) The thread segment is gated by the
    footer pref, so opt in to exercise the title-bearing render path."""
    from ziro_cli.tui import widgets as W
    from ziro_cli.tui.widgets import StatusFooter

    monkeypatch.setattr(W, "get_show_thread_in_footer", lambda: True)
    f = StatusFooter()
    f.set_session(
        agent="Generalist",
        thread="[Context: the command below is from a Claude-Code plugin run",  # UNCLOSED '['
        model="minimax/minimax-m3", provider="openrouter", effort="default",
    )
    f.set_startup({"model_ready": True, "mcp_done": False, "mcp_total": 3,
                   "mcp_connected": 2, "mcp_error": 0, "ready": False})
    assert "Context:" in f.last_text


def test_header_survives_unclosed_bracket_in_agent():
    from ziro_cli.tui.widgets import HeaderBar

    h = HeaderBar()
    h.set_session(agent="[Context: weird agent", model="m",
                  flavour="chat", provider="openrouter")
    assert "Context:" in h.last_text  # rendered (escaped), did not raise


@pytest.mark.parametrize("interactive", [True, False])
async def test_rebuild_starts_mcp_before_wiring_only_when_interactive(monkeypatch, interactive):
    """Interactive: servers start connecting while the graph is wired, yet none lands a tool
    before the wiring (the subagent menu reads the registry). Headless: wire, then await MCP."""
    import ziro.plugins.discovery as discovery
    import ziro.runtime.runner as runner_mod
    import ziro.tools.mcp_catalog as mcp_catalog

    events: list[str] = []

    class _Mgr(_FakeManager):
        def __init__(self, registry, cfg):
            super().__init__()

        async def connect_all(self):
            events.append("connect")
            await asyncio.sleep(0.01)  # a real connect waits on the network
            events.append("ingest")
            return {}

    r = _make_runner(monkeypatch, interactive=interactive)
    r._store = object()  # type: ignore[assignment]
    monkeypatch.setattr(r, "_build_llm", lambda: object())
    monkeypatch.setattr(r, "_sync_lsp", lambda registry: None)
    monkeypatch.setattr(r, "_wire_graph", lambda llm: events.append("wire"))
    monkeypatch.setattr(runner_mod, "build_local_registry", lambda store, profile: object())
    monkeypatch.setattr(runner_mod, "McpManager", _Mgr)
    monkeypatch.setattr(mcp_catalog, "resolve_agent_mcp", lambda profile: {"servers": {}})
    monkeypatch.setattr(discovery, "merge_plugin_mcp_servers", lambda cfg, **kw: cfg)
    monkeypatch.setattr(discovery, "effective_active_ids", lambda thread_id, gate=None: set())

    await r._rebuild()
    if r._mcp_task is not None:
        await r._mcp_task
    assert events == (["connect", "wire", "ingest"] if interactive else ["wire", "connect", "ingest"])
