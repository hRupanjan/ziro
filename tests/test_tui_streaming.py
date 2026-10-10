# tests/test_tui_streaming.py
from __future__ import annotations

import pytest

from ziro_cli.tui.widgets import LiveTurn, TranscriptLog
from tests.test_tui_snapshots import _SnapRunner  # reuse the deterministic stub


def _app():
    from ziro_cli.tui.app import ZiroTUI
    return ZiroTUI(_SnapRunner(), initial_theme="carbon")


class _Chunk:
    type = "AIMessageChunk"
    def __init__(self, *, content="", reasoning=""):
        self.content = content
        self.additional_kwargs = {"reasoning_content": reasoning} if reasoning else {}


class _Msg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


_AGENT = {"langgraph_node": "agent"}


@pytest.mark.asyncio
async def test_reasoning_then_answer_commits_summary_and_streams():
    from ziro.io.turn_stream import TurnStream
    async with _app().run_test() as pilot:
        app = pilot.app
        app._stream = TurnStream()
        app._reasoning_t0 = None
        app._answer_committed = False
        app._on_event({"type": "token", "chunk": (_Chunk(reasoning="Deciding…"), _AGENT)})
        app._on_event({"type": "token", "chunk": (_Chunk(content="Here"), _AGENT)})
        await pilot.pause()
        log = app.query_one(TranscriptLog)
        live = app.query_one(LiveTurn)
        # reasoning collapsed into the transcript; answer now streaming in the live region
        assert any("thought for" in str(line) for line in log.lines)
        assert live.has_answer
        assert app._reasoning_t0 is None  # span closed when the answer began


@pytest.mark.asyncio
async def test_tool_events_commit_inline_feed():
    from ziro.io.turn_stream import TurnStream
    async with _app().run_test() as pilot:
        app = pilot.app
        app._stream = TurnStream()
        app._reasoning_t0 = None
        app._answer_committed = False
        ai = _Msg(type="ai", id="m1",
                  tool_calls=[{"id": "c1", "name": "read_file", "args": {"path": "a.py"}}])
        tm = _Msg(type="tool", id="m2", tool_call_id="c1", name="read_file",
                  status="success", content="728 lines")
        app._on_event({"type": "state", "values": {"messages": [ai], "todos": [],
                                                    "active_tools": [], "usage": {}}})
        app._on_event({"type": "state", "values": {"messages": [ai, tm], "todos": [],
                                                    "active_tools": [], "usage": {}}})
        await pilot.pause()
        lines = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "read_file" in lines and "728 lines" in lines


@pytest.mark.asyncio
async def test_finalize_commits_streamed_answer_once():
    from ziro.runtime.runner import TurnResult
    from ziro.io.turn_stream import TurnStream
    async with _app().run_test() as pilot:
        app = pilot.app
        app._stream = TurnStream()
        app._reasoning_t0 = None
        app._answer_committed = False
        app._on_event({"type": "token", "chunk": (_Chunk(content="Final answer"), _AGENT)})
        await pilot.pause()
        app._finalize_turn(TurnResult(thread_id="t1", agent_id="researcher",
                                      reply="Final answer"))
        await pilot.pause()
        live = app.query_one(LiveTurn)
        lines = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert not live.has_answer and live.display is False
        assert lines.count("Final answer") == 1  # not duplicated by the res.reply fallback


@pytest.mark.asyncio
async def test_finalize_falls_back_to_reply_when_nothing_streamed():
    from ziro.runtime.runner import TurnResult
    from ziro.io.turn_stream import TurnStream
    async with _app().run_test() as pilot:
        app = pilot.app
        app._stream = TurnStream()
        app._reasoning_t0 = None
        app._answer_committed = False
        app._finalize_turn(TurnResult(thread_id="t1", agent_id="researcher",
                                      reply="Guardrail refusal"))
        await pilot.pause()
        lines = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "Guardrail refusal" in lines
