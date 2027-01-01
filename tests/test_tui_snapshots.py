"""SVG snapshot baselines for the TUI (pytest-textual-snapshot).

Each test renders a deterministic app state to SVG; the committed baseline under
tests/__snapshots__/ is diffed on every run. Update baselines deliberately with:
    uv run pytest tests/test_tui_snapshots.py --snapshot-update
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, cast

import pytest

from ziro.graph.approvals import ApprovalQueue
from ziro_cli.tui.app import ZiroTUI

if TYPE_CHECKING:
    from ziro.runtime.runner import TurnRunner


@pytest.fixture(autouse=True)
def _deterministic_header(monkeypatch):
    """Pin the environment-dependent header cells so the SVG baselines are portable
    across machines and CI. The two-stage header renders the live workspace path
    (``resolve_workspace_root``) and the version badge (``_ziro_version``) — both differ
    per checkout (``/mnt/d/…`` vs ``/home/runner/work/…`` vs ``d:\\…``, and the vcs
    version) — and the terminal title reads the real thread index. Stub all three to
    fixed values so every environment renders byte-identical output."""
    import ziro_cli.tui.widgets as widgets
    import ziro.core.paths as paths
    import ziro.state.threads_index as threads_index

    # PurePosixPath (not Path): the header renders str(resolve_workspace_root()), and
    # a native Path stringifies with OS separators (\workspace\ziro on Windows,
    # /workspace/ziro on the Linux CI runner) — the ONE byte that differed and broke
    # CI. PurePosixPath forces forward slashes on every OS.
    monkeypatch.setattr(paths, "resolve_workspace_root",
                        lambda *a, **k: PurePosixPath("/workspace/ziro"))
    monkeypatch.setattr(widgets, "_ziro_version", lambda: "v0.0.0")
    monkeypatch.setattr(threads_index, "load_index", lambda *a, **k: {})


@dataclass
class _FakeProfile:
    agent_id: str = "researcher"
    name: str | None = "Researcher"
    model: str | None = None
    # F: provider↔model coupling — ChatSession.switch_thread (and other rebuild
    # paths) always reads this, even on a fake profile reused outside the TUI
    # snapshot tests (e.g. tests/test_onboarding_commands.py's _session()).
    provider: str | None = None
    description: str = "a fake agent"
    enabled: bool = True
    voice_enabled: bool = False

    def load_voice_config(self):
        from ziro.voice.models import VoiceConfig
        return VoiceConfig(enabled=self.voice_enabled)

    def load_compaction_config(self):
        from ziro.compaction.models import CompactionConfig
        return CompactionConfig(
            model_context_window=10000, reserved_output_tokens=1000,
            schema_headroom_pct=0.05, trigger_pct=0.75,
        )


@dataclass
class _SnapRunner:
    profile: _FakeProfile = field(default_factory=_FakeProfile)
    queue: ApprovalQueue = field(default_factory=ApprovalQueue)
    thread_id: str = "t1"
    active_model: str = "anthropic/claude-x"
    active_provider: str | None = None
    reasoning_effort: str | None = "medium"

    def startup_status(self) -> dict:
        return {"build_ready": True, "model_ready": True, "mcp_connecting": 0,
                "mcp_total": 0, "mcp_done": True, "ready": True}

    async def get_state_messages(self) -> list:
        return []

    def switch_effort(self, effort: str) -> str:
        self.reasoning_effort = effort
        return effort


def snap_app_factory(runner: Any | None = None) -> ZiroTUI:
    """A ZiroTUI wired to a deterministic runner, carbon theme pinned."""
    return ZiroTUI(cast("TurnRunner", runner or _SnapRunner()), initial_theme="carbon")


def test_ctrl_t_cycle_stays_at_supported_cycle_and_recovers_from_max():
    assert ZiroTUI._THINK_CYCLE == ("off", "low", "medium", "high")
    runner = _SnapRunner(reasoning_effort="max")
    app = snap_app_factory(runner)
    switched: list[str] = []
    app._switch = lambda coro, label, clear: switched.append(label)  # type: ignore[method-assign]
    app.action_cycle_think()
    assert switched == ["reasoning → low"]


def test_idle_ui(snap_compare):
    assert snap_compare(snap_app_factory(), terminal_size=(100, 30))


@dataclass
class _ReplayRunner(_SnapRunner):
    async def get_state_messages(self) -> list:
        from langchain_core.messages import AIMessage, HumanMessage
        return [HumanMessage("hi"), HumanMessage("<ziro-context>\n## Memory\n- agent:k: SECRET-CTX\n</ziro-context>",
                additional_kwargs={"ziro_context": "full"}), AIMessage("hello")]


def test_resumed_thread_hides_context_messages(snap_compare):
    async def run_before(pilot):
        await pilot.pause()
        await pilot.app._replay_history()
        await pilot.pause()
    assert snap_compare(snap_app_factory(_ReplayRunner()), terminal_size=(100, 30), run_before=run_before)


def test_sidepane_populated(snap_compare):
    from ziro_cli.tui.messages import StateChanged

    async def run_before(pilot):
        pilot.app.action_toggle_sidebar()  # hidden by default (Task 6) — show it
        pilot.app.post_message(StateChanged(
            todos=[
                {"content": "Search the corpus", "status": "done"},
                {"content": "Summarize findings", "status": "in_progress"},
                {"content": "Draft reply", "status": "pending"},
            ],
            active_tools=["rag:search_rag", "webfetch:web_fetch"],
            used_tokens=6200,
        ))
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30),
                        run_before=run_before)


def test_context_meter_hot(snap_compare):
    from ziro_cli.tui.messages import UsageChanged

    async def run_before(pilot):
        pilot.app.post_message(UsageChanged(used_tokens=7000))  # past the 75% trigger (7000/8550 ≈ 82%)
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30),
                        run_before=run_before)


def test_approval_modal(snap_compare):
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    async def run_before(pilot):
        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: shell:run_shell",
            options=["allow", "allow_session", "deny", "allow_always"], default_action="deny")
        pilot.app.run_worker(pilot.app._approve(req))
        for _ in range(20):
            from ziro_cli.tui.modals import ApprovalModal
            if isinstance(pilot.app.screen, ApprovalModal):
                break
            await pilot.pause()
        # One extra pause after the modal is detected to let its layout pass complete
        # before snapshotting (robustness against capturing mid-render).
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30),
                        run_before=run_before)


def test_resume_turn_modal(snap_compare):
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    async def run_before(pilot):
        from ziro_cli.tui.modals import ResumeTurnModal
        req = InterruptRequest(
            kind=InterruptKind.RESUME_TURN,
            reason="The last turn on this thread was cut off. Continue it?",
            payload={"finished_calls": []}, options=["continue", "leave"], default_action="leave")
        pilot.app.run_worker(pilot.app._approve(req))
        for _ in range(20):
            if isinstance(pilot.app.screen, ResumeTurnModal):
                break
            await pilot.pause()
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)


def test_approval_modal_queue(snap_compare):
    """Two requests queued: one modal with the "1 of 2" counter, "deny" focused (it opened on its own)."""
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    async def run_before(pilot):
        from ziro_cli.tui.modals import ApprovalModal
        for reason in ("Approve tool call: shell:run_shell", "Approve tool call: files:write_file"):
            req = InterruptRequest(
                kind=InterruptKind.TOOL_PERMISSION, reason=reason,
                options=["allow", "allow_session", "deny", "allow_always"], default_action="deny")
            pilot.app.runner.queue.push(req, scope="turn:t1")
        for _ in range(20):
            if isinstance(pilot.app.screen, ApprovalModal):
                break
            await pilot.pause()
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30),
                        run_before=run_before)


def test_request_badge(snap_compare):
    """Requests queued while the user is typing: a footer badge, no modal."""
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from ziro_cli.tui.widgets import ChatInput, StatusFooter

    async def run_before(pilot):
        inp = pilot.app.query_one(ChatInput)
        inp.value = "drafting a reply"
        inp.focus()
        for reason in ("Approve tool call: shell:run_shell", "Approve tool call: files:write_file"):
            req = InterruptRequest(
                kind=InterruptKind.TOOL_PERMISSION, reason=reason,
                options=["allow", "allow_session", "deny", "allow_always"], default_action="deny")
            pilot.app.runner.queue.push(req, scope="turn:t1")
        footer = pilot.app.query_one(StatusFooter)
        for _ in range(20):
            if "requests (ctrl+r)" in footer.last_text:
                break
            await pilot.pause()
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30),
                        run_before=run_before)


def test_question_modal(snap_compare):
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    async def run_before(pilot):
        req = InterruptRequest(
            kind=InterruptKind.ASK_USER_QUESTION,
            reason="clarify",
            payload={
                "questions": [
                    {
                        "header": "Auth method",
                        "question": "Which auth method should this use?",
                        "options": [
                            {"label": "OAuth", "description": "Redirect-based, no password storage."},
                            {"label": "API key", "description": "Simple, stored server-side."},
                        ],
                        "multi_select": False,
                    },
                    {
                        "header": "Deploy targets",
                        "question": "Which environments should this ship to?",
                        "options": [
                            {"label": "Staging", "description": "Safe to break."},
                            {"label": "Production", "description": "Customer-facing."},
                        ],
                        "multi_select": True,
                    },
                ]
            },
        )
        pilot.app.run_worker(pilot.app._approve(req))
        for _ in range(20):
            from ziro_cli.tui.modals import QuestionModal
            if isinstance(pilot.app.screen, QuestionModal):
                break
            await pilot.pause()
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 40),
                        run_before=run_before)


class _StreamChunk:
    type = "AIMessageChunk"
    def __init__(self, *, content="", reasoning=""):
        self.content = content
        self.additional_kwargs = {"reasoning_content": reasoning} if reasoning else {}


class _StreamMsg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


_AGENT_META = {"langgraph_node": "agent"}


def _seed_stream(app):
    from ziro.io.turn_stream import TurnStream
    app._stream = TurnStream()
    app._reasoning_t0 = None
    app._answer_committed = False


def test_live_stream_midturn(snap_compare):
    async def run_before(pilot):
        app = pilot.app
        _seed_stream(app)
        await pilot.pause()
        app._on_event({"type": "token",
                       "chunk": (_StreamChunk(reasoning="Deciding which files to read"), _AGENT_META)})
        ai = _StreamMsg(type="ai", id="m1",
                        tool_calls=[{"id": "c1", "name": "read_file", "args": {"path": "app/tui/widgets.py"}}])
        tm = _StreamMsg(type="tool", id="m2", tool_call_id="c1", name="read_file",
                        status="success", content="728 lines")
        app._on_event({"type": "state", "values": {"messages": [ai], "todos": [],
                                                    "active_tools": ["fs:read_file"], "usage": {"total_tokens": 4200}}})
        app._on_event({"type": "state", "values": {"messages": [ai, tm], "todos": [],
                                                    "active_tools": ["fs:read_file"], "usage": {"total_tokens": 4600}}})
        app._on_event({"type": "token",
                       "chunk": (_StreamChunk(content="Here is what I found in the widget code"), _AGENT_META)})
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)


def test_live_stream_completed(snap_compare):
    from ziro.runtime.runner import TurnResult

    async def run_before(pilot):
        app = pilot.app
        _seed_stream(app)
        await pilot.pause()
        ai = _StreamMsg(type="ai", id="m1",
                        tool_calls=[{"id": "c1", "name": "grep", "args": {"pattern": "stream_token"}}])
        tm = _StreamMsg(type="tool", id="m2", tool_call_id="c1", name="grep",
                        status="success", content="3 matches in 1 file")
        app._on_event({"type": "state", "values": {"messages": [ai], "todos": [],
                                                    "active_tools": ["fs:grep"], "usage": {}}})
        app._on_event({"type": "state", "values": {"messages": [ai, tm], "todos": [],
                                                    "active_tools": ["fs:grep"], "usage": {}}})
        app._on_event({"type": "token",
                       "chunk": (_StreamChunk(content="The buffer was never painted."), _AGENT_META)})
        app._finalize_turn(TurnResult(thread_id="t1", agent_id="researcher",
                                      reply="The buffer was never painted."))
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)


def test_at_picker(snap_compare):
    from ziro_cli.tui.widgets import ChatInput

    class _Idx:
        paths = ["src/", "src/ui/shot.png", "scripts/run.sh"]

        def stale(self) -> bool:
            return False

    async def run_before(pilot):
        await pilot.pause()
        pilot.app._path_index = _Idx()
        pilot.app.query_one(ChatInput).focus()
        await pilot.press(*"look @sr")
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30),
                        run_before=run_before)


def test_demo_app_builds_torch_free():
    """Building the demo app must not pull torch — it serves the torch-free shell.
    Run in a fresh subprocess so torch already imported by this test session can't
    mask (or falsely trip) the guard (matches tests/test_instant_tui.py)."""
    code = (
        "from ziro_cli.tui.demo import build_demo_app\n"
        "import sys\n"
        "build_demo_app()\n"
        "sys.exit(1 if 'torch' in sys.modules else 0)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, (
        f"build_demo_app() pulled in torch (rc={proc.returncode}).\n{proc.stderr[:800]}"
    )


def test_fork_picker_modal(snap_compare):
    from ziro.state.fork import ForkPoint
    from ziro_cli.tui.screens.info_modals import ForkPickerModal

    async def run_before(pilot):
        await pilot.pause()
        await pilot.app.push_screen(ForkPickerModal([
            ForkPoint(1, "a1", "Paris is the capital."), ForkPoint(2, "a2", "It has 2.1M people."),
        ]))
        await pilot.pause()
        await pilot.pause()
    assert snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)


def test_fork_picker_modal_with_unavailable_points(snap_compare):
    from ziro.state.fork import ForkPoint
    from ziro_cli.tui.screens.info_modals import ForkPickerModal

    async def run_before(pilot):
        await pilot.pause()
        await pilot.app.push_screen(ForkPickerModal([
            ForkPoint(1, "a1", "Paris is the capital.", available=False),
            ForkPoint(2, "a2", "It has 2.1M people."),
        ]))
        await pilot.pause()
        await pilot.pause()
    assert snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)


def test_side_overlay(snap_compare):
    from ziro_cli.tui.screens.info_modals import SideAnswerModal

    async def run_before(pilot):
        await pilot.pause()
        await pilot.app.push_screen(SideAnswerModal(
            [("Which file?", "app.py")], "What did we decide?", "Use the sqlite saver.",
        ))
        await pilot.pause()
        await pilot.pause()
    assert snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)


def test_calls_from_code(snap_compare):
    """F60: a script is one line, its calls are under it, and the two that did not work say why."""
    async def run_before(pilot):
        from ziro.io.turn_stream import TurnStream

        app = pilot.app
        await pilot.pause()
        app._stream = TurnStream(code_mode=True)
        ai = _StreamMsg(type="ai", id="m1", tool_calls=[{"id": "c1", "name": "run_code", "args": {"code": "1"}}])
        calls = [
            {"name": "fs:grep", "args": '{"pattern": "TODO", "path": "src"}', "ok": True, "reason": "", "result": ""},
            {"name": "fs:read_file", "args": '{"path": "src/gone.py"}', "ok": False, "reason": "[error: file not found]", "result": ""},
            {"name": "shell:run_shell", "args": "git push", "ok": False, "result": "",
             "reason": "Tool 'shell:run_shell' is not permitted by policy (denied by rule 'shell:*')."},
        ]
        result = _StreamMsg(type="tool", id="m2", tool_call_id="c1", name="run_code", status="success",
                            content="2 files have a TODO", additional_kwargs={"ziro_code_calls": calls})
        app._on_event({"type": "state", "values": {"messages": [ai], "todos": [], "active_tools": [], "usage": {}}})
        app._on_event({"type": "custom", "data": {"type": "code_start", "parent_call_id": "c1", "code": "x = 1\n" * 9}})
        for i, call in enumerate(calls):
            app._on_event({"type": "custom", "data": {"type": "code_call_end", "parent_call_id": "c1", "index": i, **call}})
        app._on_event({"type": "state", "values": {"messages": [ai, result], "todos": [], "active_tools": [], "usage": {}}})
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)


@pytest.mark.parametrize("empty", [False, True], ids=["sketch", "empty"])
def test_usage_modal(snap_compare, monkeypatch, empty):
    from datetime import datetime, timezone

    from tests.test_usage_report import sketch
    from ziro_cli import usage_report

    report = sketch()
    if empty:
        report = usage_report.UsageReport("30d", datetime(2026, 12, 12, tzinfo=timezone.utc),
                                          datetime(2027, 1, 10, tzinfo=timezone.utc), None,
                                          {"chat": 0, "subagent": 0, "background": 0}, ())
    monkeypatch.setattr(usage_report, "read_usage", lambda *args, **kwargs: report)

    async def run_before(pilot):
        await pilot.app._handle_command("/usage 30d" if empty else "/usage")
        await pilot.pause()
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)
