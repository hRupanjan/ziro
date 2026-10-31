"""F26 — Instant Usable TUI.

Offline: the TUI is driven with a light fake runner (no real graph/model/torch), and
the build-readiness gate is exercised directly. The invariant under test is "fast AND
works": the shell renders + accepts input before the engine is built, and input typed
in the gap is queued, then runs in order once the runner attaches — nothing removed.
"""

from __future__ import annotations

import subprocess
import sys

from tests.test_startup_mcp import _make_runner


# --------------------------------------------------------------------------- #
# Task 4 — the TUI shell imports torch-free (so it can paint before the engine)
# --------------------------------------------------------------------------- #
def test_tui_app_import_is_torch_free():
    """Importing the TUI must NOT pull in torch — that 5.7s import belongs on the
    background build thread, not before the shell paints. Run in a fresh subprocess
    so a torch already imported by this test session can't mask a regression."""
    code = "import ziro_cli.tui.app, sys; sys.exit(1 if 'torch' in sys.modules else 0)"
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, (
        f"`import ziro_cli.tui.app` pulled in torch (rc={proc.returncode}).\n{proc.stderr[:800]}"
    )


def test_main_import_is_torch_free():
    """`python -m ziro_cli.main` must reach the TUI launch torch-free; the heavy imports
    (used only by the REPL ``chat``) load lazily, and TurnRunner builds on the bg
    thread. Guards the whole-program paint win."""
    code = "import ziro_cli.main, sys; sys.exit(1 if 'torch' in sys.modules else 0)"
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, (
        f"`import ziro_cli.main` pulled in torch (rc={proc.returncode}).\n{proc.stderr[:800]}"
    )


def test_import_prewarm_is_torch_free():
    """The picker-time prewarm imports the graph stack + langchain_openai +
    langfuse and builds the plugin registry: it must do both and stay torch-free."""
    code = (
        "import sys, threading, ziro_cli.main as M; M._start_import_prewarm().join(); "
        "[t.join() for t in threading.enumerate() if t.name == 'ziro-prewarm-plugins']; "
        "assert 'ziro.runtime.runner' in sys.modules and 'langchain_openai' in sys.modules; "
        "from ziro.plugins import discovery; assert discovery._REGISTRY is not None, 'plugins not warmed'; "
        "assert 'torch' not in sys.modules, 'prewarm pulled torch'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr[-800:]


def test_resolving_a_provider_is_torch_free():
    """Resolving a provider / reading capabilities must NOT pull torch. The registry
    and capability facade reference the adapter through a lazy ``adapter_loader``
    thunk, so only ``build_adapter`` loads a provider SDK (langchain_openai → torch).
    This is what lets the first-run wizard show a live model list, and the graph
    build size its compaction budget, without the 5.7s torch import. Fresh
    subprocess so a session-loaded torch can't mask a regression."""
    code = (
        "import sys\n"
        "from ziro.llm.registry import get_provider\n"
        "get_provider('openrouter'); get_provider('anthropic')\n"
        "sys.exit(1 if 'torch' in sys.modules else 0)"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, (
        f"resolving a provider pulled in torch (rc={proc.returncode}).\n{proc.stderr[:800]}"
    )


def test_silence_console_logging_does_not_import_transformers():
    """Regression: _silence_console_logging() (called before app.run paints) must NOT
    trigger the transformers import — that package init costs seconds and blocked the
    shell from painting."""
    code = (
        "import ziro_cli.main, sys\n"
        "ziro_cli.main._silence_console_logging()\n"
        "sys.exit(1 if 'transformers' in sys.modules else 0)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, (
        f"_silence_console_logging() imported transformers.\n{proc.stderr[:800]}"
    )


# --------------------------------------------------------------------------- #
# Task 1 — startup_status.build_ready gate
# --------------------------------------------------------------------------- #
def test_startup_status_build_ready(monkeypatch):
    r = _make_runner(monkeypatch, interactive=True)

    from ziro.core import embeddings as emb

    class _Prov:
        state = emb.EmbState.READY

    monkeypatch.setattr(emb, "get_provider", lambda: _Prov())

    r.graph = None
    s = r.startup_status()
    assert s["build_ready"] is False
    assert s["ready"] is False        # ready requires the build too

    r.graph = object()                # sentinel "compiled graph"
    s = r.startup_status()
    assert s["build_ready"] is True
    assert s["ready"] is True         # build + model + (no MCP task) settled


# --------------------------------------------------------------------------- #
# Tasks 2+3 — boot runner-less, queue input, attach + drain
# --------------------------------------------------------------------------- #
from tests.test_tui import _FakeRunner  # noqa: E402 — the offline TUI fake runner


class _BootRunner(_FakeRunner):
    """A fake runner that reports itself fully ready (for the attach/drain test)."""

    def startup_status(self) -> dict:
        return {"build_ready": True, "model_ready": True, "mcp_connecting": 0,
                "mcp_total": 0, "mcp_done": True, "ready": True}


async def test_tui_boots_without_a_runner():
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.widgets import StatusFooter

    app = ZiroTUI()  # boot mode — no runner
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.runner is None
        assert app._build_ready is False
        assert app.commands is None
        # footer shows a booting placeholder, not a crash
        assert "starting" in app.query_one(StatusFooter).last_text.lower() or \
               "—" in app.query_one(StatusFooter).last_text


async def test_input_while_booting_is_queued_not_run():
    from ziro_cli.tui.widgets import ChatInput
    from ziro_cli.tui.app import ZiroTUI

    app = ZiroTUI()
    async with app.run_test() as pilot:
        await pilot.pause()
        for line in ("hello", "world"):
            app.query_one(ChatInput).value = line
            await pilot.press("enter")
            await pilot.pause()
        assert app._pending_input == ["hello", "world"]   # queued, in order
        assert app._build_ready is False


def test_try_local_command_quit():
    from ziro_cli.tui.app import ZiroTUI

    app = ZiroTUI()
    exited = {"n": 0}
    app.exit = lambda *a, **k: exited.__setitem__("n", exited["n"] + 1)  # type: ignore[method-assign]
    assert app._try_local_command("/quit") is True
    assert exited["n"] == 1
    assert app._try_local_command("/agent x") is False   # engine-bound → not local


async def test_attach_runner_drains_queue_in_order():
    from ziro_cli.tui.widgets import ChatInput
    from ziro_cli.tui.app import ZiroTUI

    app = ZiroTUI()
    runner = _BootRunner(reply="ok")
    async with app.run_test() as pilot:
        await pilot.pause()
        for line in ("first", "second"):
            app.query_one(ChatInput).value = line
            await pilot.press("enter")
            await pilot.pause()
        assert app._pending_input == ["first", "second"]
        assert runner.runs == []                 # nothing ran while booting

        app.attach_runner(runner)
        await pilot.pause()
        await pilot.pause()

        assert app.runner is runner
        assert app._build_ready is True
        assert app.commands is not None          # commands registered on attach
        assert app._pending_input == []          # queue drained
        # both queued lines ran, in order
        assert [h.content for h in runner.runs] == ["first", "second"]
