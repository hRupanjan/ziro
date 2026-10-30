"""TUI ``/model info`` (#223): the capability lookup may fetch a catalog, so it
runs off the UI loop; with no active model it says so, like the REPL."""

from __future__ import annotations

import threading


def _text(app) -> str:
    from ziro_cli.tui.widgets import TranscriptLog

    return " ".join(str(line) for line in app.query_one(TranscriptLog).lines)


async def test_tui_model_info_runs_off_the_ui_thread(monkeypatch):
    from tests.test_tui import _FakeRunner
    from ziro_cli.commands import model_info
    from ziro_cli.tui.app import ZiroTUI

    seen: list[threading.Thread] = []

    def lines(model, provider, thread=None):
        seen.append(threading.current_thread())
        return [f"Model: {model}"]

    monkeypatch.setattr(model_info, "model_info_lines", lines)
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        assert await app._handle_command("/model info") is True
        await app.workers.wait_for_complete()
        await pilot.pause()
        text = _text(app)
    assert seen and seen[0] is not threading.main_thread()
    assert "Model: fake-model" in text


async def test_tui_model_info_without_an_active_model(monkeypatch):
    from tests.test_tui import _FakeRunner
    from ziro_cli.commands import model_info
    from ziro_cli.tui.app import ZiroTUI

    called: list[str] = []
    monkeypatch.setattr(model_info, "model_info_lines", lambda *a, **k: called.append("x") or [])
    runner = _FakeRunner()
    runner.active_model = ""
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert await app._handle_command("/model info") is True
        await app.workers.wait_for_complete()
        await pilot.pause()
        text = _text(app)
    assert called == []
    assert "No active model." in text


async def test_tui_model_info_failure_shows_an_error_and_keeps_the_app(monkeypatch):
    from tests.test_tui import _FakeRunner
    from ziro_cli.commands import model_info
    from ziro_cli.tui.app import ZiroTUI

    def boom(*a, **k):
        raise RuntimeError("catalog [down]")

    monkeypatch.setattr(model_info, "model_info_lines", boom)
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        assert await app._handle_command("/model info") is True
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.is_running
        text = _text(app)
    assert "model info failed" in text
    assert "catalog [down]" in text
