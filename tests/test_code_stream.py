"""A script's calls on the screen (F60 Task 6): the events of a real graph, and what each front-end makes of them."""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import cast

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.config import get_stream_writer
from textual.widgets import Collapsible, Static

from tests.test_code_bridge import Human, _asks, _bridge, _ctx, _echo, _tool
from tests.test_run_code_tool import SECRET, Run, _code, _env, _play, _reader, _say  # noqa: F401 - _env is a fixture
from tests.test_tui_snapshots import _FakeProfile, _SnapRunner
from ziro.code import runtime
from ziro.code.config import CodeConfig
from ziro.graph.approvals import ASK_HUMAN_KEY
from ziro.graph.interrupts import InterruptKind, InterruptRequest, _format_prompt
from ziro.permissions.models import PermissionPolicy
from ziro.runtime.runner import TurnRunner
from ziro_cli.tui.app import ZiroTUI
from ziro_cli.tui.widgets import TranscriptLog

Event = dict[str, object]


@asynccontextmanager
async def _runner(*steps: AIMessage, tools: Mapping[str, BaseTool], mode: str = "mixed",
                  policy: PermissionPolicy | None = None) -> AsyncIterator[tuple[TurnRunner, Run]]:
    """A ``TurnRunner`` that has a real graph and a scripted model, and nothing else."""
    run = await _play(tools=tools, mode=mode, policy=policy)
    run.model.steps = list(steps)
    runner = cast(TurnRunner, object.__new__(TurnRunner))
    runner.graph = run.graph  # type: ignore[assignment]
    runner._config = cast(RunnableConfig, {"recursion_limit": 60, "configurable": {
        "thread_id": "shown", "user_id": "u", "agent_id": "p", ASK_HUMAN_KEY: Human()}})
    try:
        yield runner, run
    finally:
        await runtime.close_pool()


async def _events(*steps: AIMessage, tools: Mapping[str, BaseTool], mode: str = "mixed",
                  policy: PermissionPolicy | None = None) -> list[Event]:
    """What ``on_event`` gets for one turn."""
    events: list[Event] = []
    async with _runner(*steps, tools=tools, mode=mode, policy=policy) as (runner, _):
        await runner._invoke({"messages": [HumanMessage("go")]}, events.append)
    return events


def _custom(events: list[Event]) -> list[Event]:
    return [cast(Event, e["data"]) for e in events if e["type"] == "custom"]


class _CodeProfile(_FakeProfile):
    def load_code_config(self) -> CodeConfig:
        return CodeConfig(mode="mixed")


def _app(messages: list[BaseMessage] | None = None) -> ZiroTUI:
    runner = _SnapRunner(profile=_CodeProfile())

    async def saved() -> list[BaseMessage]:
        return list(messages or [])
    runner.get_state_messages = saved  # type: ignore[method-assign]
    return ZiroTUI(cast(TurnRunner, runner), initial_theme="carbon")


def _lines(app: ZiroTUI) -> list[str]:
    return [line.text.rstrip() for line in app.query_one(TranscriptLog).lines]


async def _shown(events: list[Event]) -> list[str]:
    async with _app().run_test(size=(140, 40)) as pilot:
        app = cast(ZiroTUI, pilot.app)
        await app._begin_turn()
        for event in events:
            app._on_event(event)
        await pilot.pause()
        return _lines(app)


def _slow_first() -> BaseTool:
    """The first of the parallel reads ends last."""
    async def call(path: str) -> str:
        await asyncio.sleep(0.2 if path == "a" else 0)
        return f"text of {path}"
    return _tool(call, "read_file")


PARALLEL = "import asyncio\nr = await asyncio.gather(read_file(path='a'), read_file(path='b'), read_file(path='c'))\nlen(r)"


async def test_nested_calls_show_under_run_code_in_order(monkeypatch):
    """In the order the code made them, one line each, between the tool's own two lines."""
    events = await _events(_code(PARALLEL), tools={"fs:read_file": _slow_first()})
    ended = [e["index"] for e in _custom(events) if e["type"] == "code_call_end"]
    assert sorted(cast("list[int]", ended)) == [0, 1, 2] and ended[-1] == 0  # they did not end in order
    lines = await _shown(events)
    start = next(i for i, line in enumerate(lines) if "run_code" in line)
    calls = [i for i, line in enumerate(lines) if "fs:read_file" in line]
    assert [json.loads(lines[i].split("fs:read_file ")[1].removesuffix(": ok"))["path"] for i in calls] == ["a", "b", "c"]
    assert start < calls[0] and all(lines[i].startswith("    ") for i in calls)
    assert lines[calls[-1] + 1].strip() == "⎿ 3"


async def test_a_call_is_announced_before_it_ends():
    seen = _custom(await _events(_code("(await read_file(path='a'))['text']"), tools={"fs:read_file": _reader()}))
    assert [e["type"] for e in seen] == ["code_start", "code_call_start", "code_call_end"]
    assert {e["parent_call_id"] for e in seen} == {"c1"} and seen[1]["name"] == "fs:read_file"
    assert seen[2] == {"type": "code_call_end", "parent_call_id": "c1", "index": 0, "name": "fs:read_file",
                       "args": '{"path": "a"}', "ok": True, "reason": "", "result": "text of a"}


async def test_refused_call_shows_its_reason():
    policy = PermissionPolicy(deny=["custom:*"], dangerous_default_deny=[])
    lines = await _shown(await _events(_code("(await echo(text='x'))['ok']"), tools={"custom:echo": _echo([])}, policy=policy))
    at = next(i for i, line in enumerate(lines) if "custom:echo" in line)
    assert "failed: " in lines[at] and "is not permitted by policy" in " ".join(line.strip() for line in lines[at:at + 2])
    assert lines[at + 1].startswith("    ")  # the rest of a long reason stays under its call


async def test_events_hold_no_secret_and_no_control_characters(monkeypatch):
    """The code as well: the model may have put a key in it."""
    monkeypatch.setenv("OPENROUTER_API_KEY", SECRET)
    code = f"await echo(text={SECRET!r})\nawait echo(wrong={SECRET!r}, **{{}})\n'\x1b[2J'"
    events = _custom(await _events(_code(code), tools={"custom:echo": _echo([])}))
    assert events and SECRET not in json.dumps(events) and "[secret:OPENROUTER_API_KEY]" in str(events[0]["code"])
    assert "\x1b" not in str(events[0]["code"])


async def test_code_block_is_collapsed_and_opens():
    code = "x = 1\n" * 5 + "x  # far [b]below[/b]"
    events = await _events(_code("'first'"), _code(code, "c2"), tools={"fs:read_file": _reader()})
    async with _app().run_test(size=(140, 40)) as pilot:
        app = cast(ZiroTUI, pilot.app)
        await app._begin_turn()
        for event in events:
            app._on_event(event)
        await pilot.pause()
        lines = _lines(app)
        assert "far" not in "\n".join(lines) and any("6 lines" in line for line in lines)

        def opened() -> list[str]:
            return [str(c.query_one(".script-text", Static).render()) for c in app.screen.query(Collapsible) if not c.collapsed]

        await pilot.press("f2")
        await pilot.pause()
        assert opened() == [code]  # the latest
        await pilot.press("escape")
        row = next(i for i, line in enumerate(lines) if "1 line " in line)
        log = app.query_one(TranscriptLog)
        await pilot.click(offset=log.content_region.offset + (lines[row].index("open") + 1, row - int(log.scroll_y)))
        await pilot.pause()
        assert opened() == ["'first'"]
        await pilot.press("escape")
        app.action_clear()
        await pilot.press("f2")
        await pilot.pause()
        assert not app.screen.query(Collapsible)


async def test_prompt_says_called_from_code():
    from tests.test_tui import _shown as as_modal
    from ziro_cli.tui.modals import ApprovalModal

    human = Human()
    await _bridge(_ctx({"custom:echo": _echo([])}, human=human, policy=_asks("custom:echo"))).functions["echo"](text="x" * 300)
    (request,) = human.asked
    assert "Approve tool call: custom:echo (called from code)" in _format_prompt(request)
    async with _app().run_test(size=(80, 24)) as pilot:
        pilot.app.push_screen(as_modal(ApprovalModal, request))
        await pilot.pause()
        assert str(pilot.app.screen.query_one("#reason").render()).endswith("(called from code)")
        assert "origin" not in str(pilot.app.screen.query_one("#detail").render())
    direct = InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="Approve tool call: x", payload={"tool": "x"})
    assert "called from code" not in _format_prompt(direct)


async def test_reopened_thread_shows_the_call_list():
    """From the saved messages, with the same lines the turn showed."""
    policy = PermissionPolicy(deny=["custom:*"], dangerous_default_deny=[])
    code = "await read_file(path='a')\nawait echo(text='x')\n'the value'"
    tools = {"fs:read_file": _reader(), "custom:echo": _echo([])}
    run = await _play(_code(code), _say("read_file", "c2", path="direct"), tools=tools, policy=policy)
    live = await _shown(await _events(_code(code), tools=tools, policy=policy))
    async with _app(run.messages).run_test(size=(140, 40)) as pilot:
        app = cast(ZiroTUI, pilot.app)
        await pilot.pause()
        app.query_one(TranscriptLog).clear()
        await app._replay_history()
        await pilot.pause()
        lines = _lines(app)

        def block(shown: list[str]) -> list[str]:
            start = next(i for i, line in enumerate(shown) if "run_code" in line)
            return shown[start:start + 6]

        assert block(lines) == block(live) and "the value" in block(lines)[-1]
        assert "direct" not in "\n".join(lines)  # a direct call is not replayed, as before
        await pilot.press("f2")
        await pilot.pause()
        assert code in [str(s.render()) for s in app.screen.query(".script-text").results(Static)]


async def test_events_never_touch_stdout(capfd):
    await _events(_code("print('hello')\nawait read_file(path='a')\nawait read_file(path='bad')"), tools={"fs:read_file": _reader()})
    out, err = capfd.readouterr()
    assert out == "" and "hello" not in err and "code_call" not in err


async def test_print_mode_json_includes_nested_calls(monkeypatch):
    """With the calls of this turn only, and no new key for a turn without a script."""
    from ziro.runtime import runner as runner_mod

    tools = {"fs:read_file": _reader()}
    outs = []
    for steps in ([_code("await read_file(path='a')\nawait read_file(path='bad')")], [_say("read_file", "c9", path="a")]):
        async with _runner(*steps, tools=tools) as (made, _run):
            state = await made._invoke({"messages": [HumanMessage("go")]}, None)

            class Stub(SimpleNamespace):
                """The session of ``print_once``, with this turn's result in it."""

                def __init__(self, *_a: object, **_kw: object) -> None:
                    super().__init__(_config={}, thread_id="t", profile=SimpleNamespace())

                @asynccontextmanager
                async def session(self) -> AsyncIterator[None]:
                    yield

                def make_human(self, text: str, *_a: object, **_kw: object) -> tuple[HumanMessage, list[str]]:
                    return HumanMessage(text), []

                async def run_turn(self, *_a: object, state: dict[str, object] = state, **_kw: object) -> runner_mod.TurnResult:
                    return runner_mod.TurnResult("t", "p", "done", raw=state)

                async def display_reply(self, res: runner_mod.TurnResult) -> str:
                    return res.reply

            with monkeypatch.context() as patched:
                patched.setattr(runner_mod, "TurnRunner", Stub)
                patched.setattr(runner_mod, "_resolve_headless_mode", lambda *_a: None)
                outs.append(await runner_mod.print_once(user_id="u", message="go", thread_id=None, agent=None, attach=None))
    calls = outs[0]["code_calls"]
    assert [(c["parent_call_id"], c["name"], c["ok"]) for c in calls] == [
        ("c1", "fs:read_file", True), ("c1", "fs:read_file", False)]
    assert "cannot read bad" in calls[1]["reason"]
    json.dumps(outs[0])
    assert "code_calls" not in outs[1]


def test_only_this_turns_calls_are_reported():
    from ziro.graph.state import collect_code_calls

    def result(call_id: str) -> ToolMessage:
        return ToolMessage("", tool_call_id=call_id, additional_kwargs={"ziro_code_calls": [{"name": "x"}]})

    messages = [HumanMessage("one"), result("old"), HumanMessage("two"), result("new"), ToolMessage("", tool_call_id="plain")]
    assert collect_code_calls(messages) == [{"parent_call_id": "new", "name": "x"}]


async def test_off_streams_what_it_streamed_before():
    """A host's tool may write to LangGraph's custom stream. Nobody got that before, and nobody does now."""
    async def call() -> str:
        get_stream_writer()({"type": "mine"})
        return "ok"

    for mode in ("off", "mixed"):
        events = await _events(_say("chatty"), tools={"custom:chatty": _tool(call, "chatty")}, mode=mode)
        assert {e["type"] for e in events} <= {"token", "state"}


async def test_a_childs_calls_stay_out_of_its_parents_stream():
    """As its tokens and its direct calls do: the parent shows one line for the child."""
    async def spawn() -> str:
        child = await _play(_code("await read_file(path='a')", "nested"), tools={"fs:read_file": _reader()})
        return child.text("nested")

    events = await _events(_say("spawn"), tools={"custom:spawn": _tool(spawn, "spawn")})
    assert _custom(events) == []
    assert any("Calls: 1" in str(e) for e in events)  # the child did run its script


def test_a_result_that_came_without_its_events_still_shows_its_calls():
    """The saved list fills what the stream did not show, and an event that comes late adds no second line."""
    from ziro.io.turn_stream import TurnStream

    records = [{"name": "fs:grep", "args": "{}", "ok": True, "reason": "", "result": ""}] * 2
    event = {"type": "code_call_end", "parent_call_id": "c1", "index": 1, **records[1]}
    done = ToolMessage("2", id="m", name="run_code", tool_call_id="c1", additional_kwargs={"ziro_code_calls": records})
    stream = TurnStream()
    assert stream.on_custom(event) == []  # the first call is not there yet
    assert [e.kind for e in stream.on_state({"messages": [done]})] == ["code_call_end", "code_call_end", "tool_end"]
    assert stream.on_custom(event) == [] and stream.on_custom("nope") == [] and stream.on_custom({"type": "other"}) == []


@pytest.mark.parametrize("code_mode", [False, True])
def test_only_an_agent_with_the_setting_hides_the_code_argument(code_mode):
    from ziro.io.turn_stream import TurnStream

    (event,) = TurnStream(code_mode=code_mode).on_state({"messages": [_code("1 + 1")]})
    assert event.args == ("" if code_mode else "1 + 1")
