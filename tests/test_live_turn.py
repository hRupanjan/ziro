from __future__ import annotations

from textual.app import App, ComposeResult

from ziro_cli.tui.widgets import LiveTurn, TranscriptLog


class _Harness(App):
    def compose(self) -> ComposeResult:
        yield TranscriptLog(id="t")
        yield LiveTurn(id="l")


async def test_liveturn_reasoning_then_take():
    async with _Harness().run_test() as pilot:
        live = pilot.app.query_one(LiveTurn)
        assert live.display is False
        live.push_reasoning("thinking…")
        assert live.has_reasoning and live.display is True
        assert live.take_reasoning() == "thinking…"
        assert not live.has_reasoning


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


async def test_transcript_commit_helpers_render_expected_text():
    async with _Harness().run_test() as pilot:
        log = pilot.app.query_one(TranscriptLog)
        log.commit_reasoning(4.0)
        log.commit_tool_start("read_file", "a.py")
        log.commit_tool_end("success", "728 lines")
        await pilot.pause()
        rendered = "\n".join(line.text for line in log.lines)  # .text = plain, un-segmented
        assert "⏿ thought for 4s" in rendered
        assert "⏺ read_file(a.py)" in rendered
        assert "⎿ 728 lines" in rendered


async def test_commit_reasoning_floors_at_one_second():
    async with _Harness().run_test() as pilot:
        log = pilot.app.query_one(TranscriptLog)
        log.commit_reasoning(0.2)  # sub-second → floors to 1s, never "0s"
        await pilot.pause()
        rendered = "\n".join(line.text for line in log.lines)
        assert "thought for 1s" in rendered


async def test_commit_tool_end_error_uses_default_text():
    async with _Harness().run_test() as pilot:
        log = pilot.app.query_one(TranscriptLog)
        log.commit_tool_end("error", "")  # empty preview on error → "error", not blank
        await pilot.pause()
        rendered = "\n".join(line.text for line in log.lines)
        assert "⎿ error" in rendered


async def test_tool_calls_are_separated_by_blank_line():
    async with _Harness().run_test() as pilot:
        log = pilot.app.query_one(TranscriptLog)
        log.commit_tool_start("read_file", "a.py")
        log.commit_tool_end("success", "1 line")
        log.commit_tool_start("grep", "x")
        await pilot.pause()
        lines = [line.text for line in log.lines]
        # find the two ⏺ rows; there must be a blank row between the first block and
        # the second call (separation the user asked for).
        starts = [i for i, ln in enumerate(lines) if "⏺" in ln]
        assert len(starts) == 2
        between = lines[starts[0] + 1:starts[1]]
        assert any(ln.strip() == "" for ln in between)


async def test_stream_token_removed():
    # The dead buffer path is gone.
    assert not hasattr(TranscriptLog, "stream_token")


async def test_write_survives_positional_scroll_end_replay():
    """Textual replays pre-size writes as (content, width, expand, shrink,
    scroll_end) positional tuples; the override must not collide on scroll_end."""
    async with _Harness().run_test() as pilot:
        log = pilot.app.query_one(TranscriptLog)
        # 5-positional deferred-render shape (content + width/expand/shrink/scroll_end).
        log.write("deferred line", None, False, True, False)
        await pilot.pause()
        assert any("deferred line" in str(line) for line in log.lines)
