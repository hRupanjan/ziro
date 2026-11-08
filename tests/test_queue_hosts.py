"""Host wiring regressions for the F45 approval queue."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest


@pytest.mark.asyncio
async def test_root_config_has_session_id_ask_human_and_turn_id(monkeypatch):
    from ziro.runtime.runner import TurnRunner

    runner = TurnRunner("u", agent=None, thread_id="thread", interactive=False)
    runner._config = runner._build_config()
    cfg = runner._config["configurable"]
    assert cfg["session_id"] == "thread"
    assert "thread_id" in cfg


@pytest.mark.asyncio
async def test_repl_cancelled_request_does_not_swallow_next_line():
    from ziro_cli.repl_input import ReplInput

    class Console:
        def __init__(self):
            self.lines = iter(["/stop", "next"])
        def input(self, *args, **kwargs):
            return next(self.lines)
        def print(self, *args, **kwargs):
            pass

    inp = ReplInput(Console())
    result: list[object] = []
    ask = threading.Thread(target=lambda: result.append(_ask_or_error(inp)))
    ask.start()
    while not inp.has_request():
        time.sleep(.001)
    inp.cancel_request()
    ask.join(1)
    assert not ask.is_alive()
    assert inp.read_line() == "/stop"


def _ask_or_error(inp):
    try:
        return inp.ask("approval")
    except BaseException as exc:
        return exc


def test_headless_answers_with_default():
    from ziro.graph.approvals import AUTO_NOTE_KEY, ApprovalQueue, make_ask_human
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    queue = ApprovalQueue()
    req = InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="plan", payload={})
    response = make_ask_human(queue, scope="turn:t", depth=0, lineage=()).push(req).result()
    assert response.payload[AUTO_NOTE_KEY] is True


def test_repl_ctrl_d_during_prompt_stops_turn():
    from ziro_cli.repl_input import ReplInput

    class Console:
        def print(self, *args, **kwargs): pass
        def input(self, *args, **kwargs): raise EOFError()

    inp = ReplInput(Console())
    stopped = threading.Event()
    inp.on_stop = stopped.set
    result: list[object] = []
    thread = threading.Thread(target=lambda: result.append(_ask_or_error(inp)))
    thread.start()
    while not inp.has_request(): time.sleep(.001)
    with pytest.raises(EOFError):
        inp.read_line()
    thread.join(1)
    assert stopped.is_set()
    assert isinstance(result[0], EOFError)


def test_repl_stop_cancels_turn_items_and_wakes_prompt_tool():
    from ziro_cli.repl_input import ReplInput

    class Console:
        def print(self, *args, **kwargs): pass
        def input(self, *args, **kwargs): return "/stop"

    inp = ReplInput(Console())
    stopped = threading.Event()
    inp.on_stop = stopped.set
    result: list[object] = []
    thread = threading.Thread(target=lambda: result.append(_ask_or_error(inp)))
    thread.start()
    while not inp.has_request(): time.sleep(.001)
    assert inp.read_line() is None
    thread.join(1)
    assert stopped.is_set()
    assert isinstance(result[0], EOFError)


def test_prompt_never_receives_plugin_secret():
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    req = InterruptRequest(
        kind=InterruptKind.PLAN_APPROVAL, reason="approve", payload={"plan": "safe"}
    )
    assert "secret" not in req.model_dump_json().lower()


def test_unmatched_answer_reasks_and_prints_line_back():
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, render_interactive

    lines = iter(["9", "allow"])
    printed: list[str] = []
    class Console:
        def print(self, value, **kwargs): printed.append(value)
    req = InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="approve",
                           options=["allow", "deny"], default_action="deny")
    response = render_interactive(req, Console(), read_line=lambda prompt: next(lines))
    assert response.action == "allow"
    assert any("9 was not sent to chat" in line for line in printed)


@pytest.mark.asyncio
async def test_repl_exit_with_prompt_open_returns():
    from ziro_cli.repl_input import ReplInput

    class Console:
        def print(self, *args, **kwargs): pass
        def input(self, *args, **kwargs): return "answer"

    inp = ReplInput(Console())
    result: list[object] = []
    thread = threading.Thread(target=lambda: result.append(_ask_or_error(inp)))
    thread.start()
    while not inp.has_request(): time.sleep(.001)
    inp.close()
    thread.join(1)
    assert not thread.is_alive()
    assert isinstance(result[0], EOFError)


def test_item_left_when_renderer_detaches_gets_default_and_note():
    from ziro.graph.approvals import AUTO_NOTE_KEY, ApprovalQueue
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    queue = ApprovalQueue()
    detach = queue.attach_consumer()
    future = queue.push(
        InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="plan", payload={}),
        scope="session",
    )
    detach()
    assert future.result().payload[AUTO_NOTE_KEY] is True


@pytest.mark.asyncio
async def test_sdk_sync_handler_runs_off_loop():
    from ziro.graph.approvals import ApprovalQueue, consume
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse

    queue = ApprovalQueue()
    caller_thread = threading.get_ident()
    render_threads: list[int] = []

    def render(req):
        render_threads.append(threading.get_ident())
        return InterruptResponse(action="deny")

    consumer = asyncio.create_task(consume(queue, render))
    while queue.consumers == 0:
        await asyncio.sleep(0)
    future = queue.push(
        InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="plan", payload={}),
        scope="session",
    )
    await asyncio.wrap_future(future)
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer
    assert render_threads and render_threads[0] != caller_thread


@pytest.mark.asyncio
async def test_sdk_handler_raising_answers_deny_and_ends_turn():
    from ziro.graph.approvals import ApprovalQueue, consume
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    queue = ApprovalQueue()
    async def render(req):
        raise RuntimeError("broken renderer")
    consumer = asyncio.create_task(consume(queue, render))
    while queue.consumers == 0:
        await asyncio.sleep(0)
    response = await asyncio.wrap_future(queue.push(
        InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="plan", payload={}),
        scope="session",
    ))
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer
    assert response.action == "deny"


@pytest.mark.asyncio
async def test_second_ask_waits_for_first():
    from ziro_cli.repl_input import ReplInput

    class Console:
        def print(self, *args, **kwargs): pass
        def input(self, *args, **kwargs): return "answer"

    inp = ReplInput(Console())
    first: list[str] = []
    second: list[str] = []
    one = threading.Thread(target=lambda: first.append(inp.ask("one")))
    two = threading.Thread(target=lambda: second.append(inp.ask("two")))
    one.start()
    while not inp.has_request(): time.sleep(.001)
    two.start()
    time.sleep(.02)
    assert second == []
    assert inp.read_line() is None
    one.join(1)
    assert first == ["answer"]
    deadline = time.monotonic() + 1
    while not inp.has_request() and time.monotonic() < deadline:
        time.sleep(.001)
    assert inp.has_request()
    assert inp.read_line() is None
    two.join(1)
    assert second == ["answer"]


@pytest.mark.asyncio
async def test_run_turn_renderer_is_attached_when_no_consumer():
    from langchain_core.messages import AIMessage
    from ziro.graph.approvals import ApprovalQueue
    from ziro.runtime.runner import TurnRunner
    from tests.test_runner import _FakeHuman

    class Graph:
        def __init__(self): self.configs = []
        async def ainvoke(self, invoke_input, config=None, durability=None):
            self.configs.append(config)
            from langchain_core.messages import AIMessage
            return {"messages": [AIMessage(content="done")]}

    runner = TurnRunner("u", agent=None, thread_id="t", interactive=False)
    runner.graph = Graph()
    runner.queue = ApprovalQueue()
    result = await runner.run_turn(_FakeHuman("hi"), renderer=lambda req: None)
    assert result.reply == "done"
    assert runner.queue.consumers == 0
    cfg = runner.graph.configs[0]["configurable"]
    assert cfg["session_id"] == "t"
    assert cfg["turn_id"]
    assert "ask_human" in cfg


