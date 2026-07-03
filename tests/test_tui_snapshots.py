"""SVG snapshot baselines for the TUI (pytest-textual-snapshot).

Each test renders a deterministic app state to SVG; the committed baseline under
tests/__snapshots__/ is diffed on every run. Update baselines deliberately with:
    uv run pytest tests/test_tui_snapshots.py --snapshot-update
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass, field
from typing import Any

from app.tui.app import DeepAgentTUI


@dataclass
class _FakeProfile:
    agent_id: str = "researcher"
    name: str | None = "Researcher"
    model: str | None = None
    description: str = "a fake agent"
    enabled: bool = True
    voice_enabled: bool = False

    def load_voice_config(self):
        from app.voice.models import VoiceConfig
        return VoiceConfig(enabled=self.voice_enabled)

    def load_compaction_config(self):
        from app.compaction.models import CompactionConfig
        return CompactionConfig(
            model_context_window=10000, reserved_output_tokens=1000,
            schema_headroom_pct=0.05, trigger_pct=0.75,
        )


@dataclass
class _SnapRunner:
    profile: _FakeProfile = field(default_factory=_FakeProfile)
    thread_id: str = "t1"
    active_model: str = "anthropic/claude-x"
    reasoning_effort: str | None = "medium"

    def startup_status(self) -> dict:
        return {"build_ready": True, "model_ready": True, "mcp_connecting": 0,
                "mcp_total": 0, "mcp_done": True, "ready": True}

    async def get_state_messages(self) -> list:
        return []


def snap_app_factory(runner: Any | None = None) -> DeepAgentTUI:
    """A DeepAgentTUI wired to a deterministic runner, carbon theme pinned."""
    return DeepAgentTUI(runner or _SnapRunner(), initial_theme="carbon")


def test_idle_ui(snap_compare):
    assert snap_compare(snap_app_factory(), terminal_size=(100, 30))


def test_sidepane_populated(snap_compare):
    from app.tui.messages import StateChanged

    async def run_before(pilot):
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
    from app.tui.messages import UsageChanged

    async def run_before(pilot):
        pilot.app.post_message(UsageChanged(used_tokens=7000))  # past the 75% trigger (7000/8550 ≈ 82%)
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30),
                        run_before=run_before)


def test_approval_modal(snap_compare):
    from app.graph.interrupts import InterruptKind, InterruptRequest

    async def run_before(pilot):
        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: shell:run_shell",
            options=["allow", "deny", "allow_always"], default_action="deny")
        pilot.app.run_worker(pilot.app._approve(req))
        for _ in range(20):
            from app.tui.modals import ApprovalModal
            if isinstance(pilot.app.screen, ApprovalModal):
                break
            await pilot.pause()
        # One extra pause after the modal is detected to let its layout pass complete
        # before snapshotting (robustness against capturing mid-render).
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30),
                        run_before=run_before)


def test_question_modal(snap_compare):
    from app.graph.interrupts import InterruptKind, InterruptRequest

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
            from app.tui.modals import QuestionModal
            if isinstance(pilot.app.screen, QuestionModal):
                break
            await pilot.pause()
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 40),
                        run_before=run_before)


def test_demo_app_builds_torch_free():
    """Building the demo app must not pull torch — it serves the torch-free shell.
    Run in a fresh subprocess so torch already imported by this test session can't
    mask (or falsely trip) the guard (matches tests/test_instant_tui.py)."""
    code = (
        "from app.tui.demo import build_demo_app\n"
        "import sys\n"
        "build_demo_app()\n"
        "sys.exit(1 if 'torch' in sys.modules else 0)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, (
        f"build_demo_app() pulled in torch (rc={proc.returncode}).\n{proc.stderr[:800]}"
    )
