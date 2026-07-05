from __future__ import annotations

import pytest
from textual.app import App, ComposeResult

from app.tui.widgets import LiveTurn, TranscriptLog


class _Harness(App):
    def compose(self) -> ComposeResult:
        yield TranscriptLog(id="t")
        yield LiveTurn(id="l")


@pytest.mark.asyncio
async def test_liveturn_reasoning_then_take():
    async with _Harness().run_test() as pilot:
        live = pilot.app.query_one(LiveTurn)
        assert live.display is False
        live.push_reasoning("thinking…")
        assert live.has_reasoning and live.display is True
        assert live.take_reasoning() == "thinking…"
        assert not live.has_reasoning


@pytest.mark.asyncio
async def test_liveturn_answer_take_and_clear():
    async with _Harness().run_test() as pilot:
        live = pilot.app.query_one(LiveTurn)
        live.push_answer("Hel")
        live.push_answer("lo")
        assert live.has_answer
        assert live.take_answer() == "Hello"
        live.push_answer("x")
        live.clear()
        assert not live.has_answer and live.display is False


@pytest.mark.asyncio
async def test_transcript_commit_helpers_write_lines():
    async with _Harness().run_test() as pilot:
        log = pilot.app.query_one(TranscriptLog)
        # Should not raise and should write a line each (RichLog.lines grows).
        before = len(log.lines)
        log.commit_reasoning(4.0)
        log.commit_tool_start("read_file", "a.py")
        log.commit_tool_end("success", "728 lines")
        await pilot.pause()
        assert len(log.lines) > before


@pytest.mark.asyncio
async def test_stream_token_removed():
    # The dead buffer path is gone.
    assert not hasattr(TranscriptLog, "stream_token")
