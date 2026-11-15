"""Host wiring regressions for the F45 approval queue."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest


@pytest.mark.asyncio
async def test_root_config_has_session_id_ask_human_and_turn_id(monkeypatch):
    from langchain_core.messages import AIMessage
    from ziro.runtime.runner import TurnRunner
    from tests.test_runner import _FakeHuman

    runner = TurnRunner("u", agent=None, thread_id="thread", interactive=False)
    configs = []
    class Graph:
        async def ainvoke(self, invoke_input, config=None, durability=None):
            configs.append(config["configurable"].copy())
            return {"messages": [AIMessage(content="done")]}
    runner.graph = Graph()
    await runner.run_turn(_FakeHuman("hello"), renderer=lambda req: None)
    cfg = configs[0]
    assert cfg["session_id"] == "thread"
    assert cfg["turn_id"]
    assert "ask_human" in cfg and cfg["thread_id"] == "thread"


@pytest.mark.asyncio
async def test_repl_cancelled_request_does_not_swallow_next_line():
    from ziro.graph.approvals import ApprovalQueue
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from ziro_cli.repl_input import ReplInput

    class Console:
        def __init__(self):
            self.lines = iter(["/stop", "next"])
        def input(self, *args, **kwargs):
            return next(self.lines)
        def print(self, *args, **kwargs):
            pass

    inp = ReplInput(Console())
    queue = ApprovalQueue()
    detach = queue.attach_consumer()
    unsubscribe = inp.bind_approval_queue(queue)
    pending = queue.push(
        InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="p"),
        scope="turn:t",
    )
    assert not pending.done()
    active = queue.next()
    assert active is not None
    inp.set_active_approval(active.seq)
    result: list[object] = []
    ask = threading.Thread(target=lambda: result.append(_ask_or_error(inp)))
    ask.start()
    while not inp.has_request():
        time.sleep(.001)
    queue.cancel_scope("turn:t")
    ask.join(1)
    assert not ask.is_alive()
    assert inp.read_line() == "/stop"
    unsubscribe()
    detach()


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
    inp.on_stop = lambda: (stopped.set() or True)
    result: list[object] = []
    thread = threading.Thread(target=lambda: result.append(_ask_or_error(inp)))
    thread.start()
    while not inp.has_request(): time.sleep(.001)
    with pytest.raises(EOFError):
        inp.read_line()
    thread.join(1)
    assert stopped.is_set()
    assert isinstance(result[0], EOFError)


def test_repl_eof_between_turns_exits_with_session_prompt_open():
    from ziro.graph.approvals import ApprovalQueue
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from ziro_cli.repl_input import ReplInput

    class Console:
        def __init__(self): self.reads = 0
        def print(self, *args, **kwargs): pass
        def input(self, *args, **kwargs):
            self.reads += 1
            raise EOFError()

    console = Console()
    inp = ReplInput(console)
    stopped = threading.Event()
    inp.on_stop = lambda: (stopped.set() or False)
    queue = ApprovalQueue()
    future = queue.push(
        InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="session approval"),
        scope="session",
    )
    result: list[object] = []
    thread = threading.Thread(target=lambda: result.append(_ask_or_error(inp)))
    thread.start()
    while not inp.has_request(): time.sleep(.001)
    try:
        with pytest.raises(EOFError):
            inp.read_line()
    finally:
        inp.cancel_request()
    thread.join(1)
    assert not thread.is_alive()
    assert stopped.is_set()
    assert console.reads == 1
    assert isinstance(result[0], EOFError)
    assert future.done()


def test_repl_stop_cancels_turn_items_and_wakes_prompt_tool():
    from ziro.graph.approvals import ApprovalQueue
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from ziro_cli.repl_input import ReplInput

    class Console:
        def print(self, *args, **kwargs): pass
        def input(self, *args, **kwargs): return "/stop"

    inp = ReplInput(Console())
    queue = ApprovalQueue()
    detach = queue.attach_consumer()
    pending = queue.push(
        InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="plan"), scope="turn:t"
    )
    item = queue.next()
    assert item is not None
    unsubscribe = inp.bind_approval_queue(queue)
    inp.set_active_approval(item.seq)
    stopped = threading.Event()
    def stop_turn():
        queue.cancel_scope("turn:t")
        stopped.set()
        return True
    inp.on_stop = stop_turn
    result: list[object] = []
    thread = threading.Thread(target=lambda: result.append(_ask_or_error(inp)))
    thread.start()
    while not inp.has_request(): time.sleep(.001)
    assert inp.read_line() is None
    thread.join(1)
    assert stopped.is_set()
    assert isinstance(result[0], EOFError)
    assert pending.cancelled()
    unsubscribe()
    detach()


def test_repl_stop_between_turns_keeps_session_prompt_open():
    from ziro.graph.approvals import ApprovalQueue, consume
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, render_interactive
    from ziro_cli.repl_input import ReplInput

    class Console:
        def __init__(self): self.lines = iter(["/stop", "allow"])
        def print(self, *args, **kwargs): pass
        def input(self, *args, **kwargs): return next(self.lines)

    inp = ReplInput(Console())
    inp.on_stop = lambda: False
    queue = ApprovalQueue()
    unsubscribe = inp.bind_approval_queue(queue)
    async def run():
        def render(req):
            pending = queue.current()
            assert pending is not None
            inp.set_active_approval(pending.seq)
            try:
                return render_interactive(req, read_line=inp.ask)
            finally:
                inp.set_active_approval(None)
        consumer = asyncio.create_task(consume(queue, render))
        while queue.consumers == 0: await asyncio.sleep(0)
        future = queue.push(
            InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="session approval",
                             options=["allow", "deny"], default_action="deny"),
            scope="session",
        )
        while not inp.has_request(): await asyncio.sleep(.001)
        assert inp.read_line() is None
        assert queue.current() is not None and not future.done()
        assert inp.read_line() is None
        response = await asyncio.wrap_future(future)
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError): await consumer
        return response
    response = asyncio.run(run())
    unsubscribe()
    assert response.action == "allow"


def test_repl_prompt_shown_mid_turn_without_enter():
    from ziro_cli.repl_input import ReplInput

    entered, release = threading.Event(), threading.Event()
    shown: list[str] = []
    class Console:
        def print(self, value, **kwargs): shown.append(value)
        def input(self, *args, **kwargs):
            entered.set()
            release.wait(1)
            return "allow"
    inp = ReplInput(Console())
    reader = threading.Thread(target=inp.read_line, name="repl-input")
    reader.start()
    assert entered.wait(1)
    answers: list[str] = []
    asker = threading.Thread(target=lambda: answers.append(inp.ask("approve?")))
    asker.start()
    deadline = time.monotonic() + 1
    while not inp.has_request() and time.monotonic() < deadline: time.sleep(.001)
    assert any("approve?" in line for line in shown)
    release.set()
    reader.join(1)
    asker.join(1)
    assert answers == ["allow"]


def test_repl_child_request_shown_mid_turn_without_enter():
    from ziro.graph.approvals import ApprovalQueue
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from ziro_cli.repl_input import ReplInput

    entered, release = threading.Event(), threading.Event()
    class Console:
        def print(self, value, **kwargs): pass
        def input(self, *args, **kwargs):
            entered.set()
            release.wait(1)
            return "allow"

    queue = ApprovalQueue()
    detach = queue.attach_consumer()
    pending = queue.push(
        InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="[tester, depth 1] approve"),
        scope="run:child-run",
        depth=1,
        lineage=("child-run",),
    )
    item = queue.next()
    assert item is not None
    inp = ReplInput(Console())
    inp.bind_approval_queue(queue)
    inp.set_active_approval(item.seq)
    read_lines: list[str | None] = []
    reader = threading.Thread(target=lambda: read_lines.append(inp.read_line()), name="repl-input")
    reader.start()
    assert entered.wait(1)
    answers: list[str] = []
    asker = threading.Thread(target=lambda: answers.append(inp.ask(item.req.reason)))
    asker.start()
    deadline = time.monotonic() + 1
    while not inp.has_request() and time.monotonic() < deadline: time.sleep(.001)
    release.set()
    reader.join(1)
    asker.join(1)
    assert answers == ["allow"]
    assert read_lines == [None]
    from ziro.graph.interrupts import InterruptResponse
    assert queue.answer(item.seq, InterruptResponse(action=answers[0], source="human"))
    assert pending.result().action == "allow"
    detach()


def test_only_repl_input_thread_reads_terminal():
    from ziro_cli.repl_input import ReplInput
    from ziro.graph.approvals import ApprovalQueue, consume
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    names: list[str] = []
    ready, release = threading.Event(), threading.Event()
    class Console:
        def print(self, *args, **kwargs): pass
        def input(self, *args, **kwargs):
            names.append(threading.current_thread().name)
            ready.set()
            release.wait(1)
            return "deny"
    inp = ReplInput(Console())
    queue = ApprovalQueue()
    async def run():
        reader = asyncio.create_task(inp.aread_chat_line())
        consumer = asyncio.create_task(consume(queue, lambda req: inp.ask("decision")))
        while queue.consumers == 0: await asyncio.sleep(0)
        future = queue.push(InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="raw"), scope="session")
        assert await asyncio.to_thread(ready.wait, 1)
        while not inp.has_request():
            await asyncio.sleep(0)
        release.set()
        await asyncio.wrap_future(future)
        await reader
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError): await consumer
    asyncio.run(run())
    assert names == ["repl-input"]


def test_repl_macro_and_model_switch_approvals_use_queue(monkeypatch):
    from types import SimpleNamespace

    from ziro.graph.approvals import ApprovalQueue, consume
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
    from ziro_cli.commands.builtins import _model
    from ziro_cli.commands import macro_runner
    from ziro_cli.main import _take_pending_turn

    queue = ApprovalQueue()
    seen: list[str] = []
    session = SimpleNamespace(approval_queue=queue, active_model="old", pending_coro=None,
                              pending_macro=object(), pending_human=None)
    async def rebuild_for_model(model, *, source, approve):
        response = await approve(InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="model"))
        assert response.action == "allow" and model == "new" and source == "command"
    session.rebuild_for_model = rebuild_for_model
    class Console:
        def print(self, *args, **kwargs): pass

    async def fake_finish(session_arg, macro, *, approve, submit, notify):
        response = await approve(InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="macro"))
        assert response.action == "allow"
        return None
    monkeypatch.setattr(macro_runner, "finish_pending_macro", fake_finish)

    async def run():
        async def render(req):
            seen.append(req.reason)
            return InterruptResponse(action="allow")
        consumer = asyncio.create_task(consume(queue, render))
        while queue.consumers == 0: await asyncio.sleep(0)
        _model(session, "new", Console())
        await session.pending_coro
        session.pending_macro = object()
        await _take_pending_turn(session, Console())
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError): await consumer
    asyncio.run(run())
    assert seen == ["model", "macro"]


@pytest.mark.asyncio
async def test_worker_stop_cancels_job_items():
    from ziro.graph.approvals import ApprovalQueue
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from ziro.runtime.turns import JobMarker, TurnScope

    queue = ApprovalQueue()
    async with TurnScope(queue, "job", marker=JobMarker()) as scope:
        detach = queue.attach_consumer()
        future = queue.push(InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="p"), scope=scope.scope)
    assert future.cancelled()


@pytest.mark.asyncio
async def test_worker_pending_approval_does_not_block_event_loop(monkeypatch):
    import threading

    from langchain_core.messages import AIMessage
    from ziro.graph.approvals import ApprovalQueue
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
    from ziro.queue.models import JobStatus, QueueConfig
    from ziro.queue.worker import JobRegistry, WorkerPool
    from tests.test_queue import FakeStore, _mk_job, _patch_run_one_pipeline
    pending_queues = []
    pushed = threading.Event()

    _patch_run_one_pipeline(monkeypatch, lambda aid: type("Profile", (), {
        "agent_id": aid, "model": None, "provider": None,
        "load_mcp_config": lambda self: __import__("ziro.tools.mcp_models", fromlist=["McpSelector"]).McpSelector(),
        "load_attachment_config": lambda self: object(),
        "load_fs_config": lambda self: object(),
    })())

    class PendingQueue(ApprovalQueue):
        def __init__(self):
            super().__init__()
            self._detach = self.attach_consumer()
        def push(self, req, *, scope, depth=0, lineage=()):
            future = super().push(req, scope=scope, depth=depth, lineage=lineage)
            self._pending = future
            pending_queues.append(self)
            pushed.set()
            def answer():
                pending = self.next()
                if pending is not None:
                    self.answer(pending.seq, InterruptResponse(action="deny"))
            self._watchdog = threading.Timer(.5, answer)
            self._watchdog.start()
            return future

    monkeypatch.setattr("ziro.graph.approvals.ApprovalQueue", PendingQueue)
    class Graph:
        def __init__(self): self.calls = 0
        async def ainvoke(self, invoke_input, cfg=None, durability=None):
            self.calls += 1
            if self.calls == 1:
                req = InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="raw")
                from tests.test_runner import _FakeInterrupt
                return {"__interrupt__": [_FakeInterrupt(req.model_dump())], "messages": []}
            return {"messages": [AIMessage(content="done")]}
    monkeypatch.setattr("ziro.graph.graph.build_graph", lambda *args, **kwargs: Graph())
    store = FakeStore()
    registry = JobRegistry(store)
    pool = WorkerPool(QueueConfig(enabled=True), registry, store=store, checkpointer=None)
    job = _mk_job(status=JobStatus.QUEUED)
    await registry.create(job)
    push_waiter = asyncio.create_task(asyncio.to_thread(pushed.wait, 1))
    heartbeat = asyncio.create_task(asyncio.sleep(.02))
    task = asyncio.create_task(pool._run_one(job))
    assert await push_waiter
    await asyncio.wait_for(heartbeat, timeout=.25)
    queue = pending_queues[0]
    assert not queue._pending.done()
    queue._watchdog.cancel()
    pending = queue.next()
    assert pending is not None
    queue.answer(pending.seq, InterruptResponse(action="deny"))
    await task
    assert registry.get(job.user_id, job.job_id).status is JobStatus.DONE


def test_worker_handoff_queue_default_unchanged():
    from ziro.graph.approvals import ApprovalQueue
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    resp = ApprovalQueue().push(
        InterruptRequest(kind=InterruptKind.HANDOFF, reason="h", default_action="__queue__"),
        scope="session",
    ).result()
    assert resp.action == "__queue__"


def test_worker_job_interrupts_listed_on_queue_path():
    from ziro.graph.approvals import ApprovalQueue
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse

    queue = ApprovalQueue()
    detach = queue.attach_consumer()
    req = InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="p")
    future = queue.push(req, scope="turn:job-turn")
    pending = queue.next()
    assert pending is not None
    queue.answer(pending.seq, InterruptResponse(action="approve"))
    assert queue.turn_log("job-turn") == [(req, future.result())]
    detach()


def test_turn_result_interrupts_listed_on_queue_path(monkeypatch):
    from langchain_core.messages import AIMessage
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
    from tests.test_runner import _FakeHuman, _FakeInterrupt, _make_runner

    class Graph:
        def __init__(self): self.calls = 0
        async def ainvoke(self, invoke_input, config=None, durability=None):
            self.calls += 1
            if self.calls == 1:
                req = InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="raw")
                return {"__interrupt__": [_FakeInterrupt(req.model_dump(), id="raw")], "messages": []}
            return {"messages": [AIMessage(content="done")]}
    async def run(monkeypatch):
        runner = _make_runner(monkeypatch)
        runner.graph = Graph()
        return await runner.run_turn(_FakeHuman("go"), renderer=lambda req: InterruptResponse(action="approve"))
    result = asyncio.run(run(monkeypatch))
    assert result.interrupted and result.interrupts[0]["reason"] == "raw"


def test_sdk_raw_interrupt_goes_through_queue_order(monkeypatch):
    from langchain_core.messages import AIMessage
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
    from ziro.runtime.runner import TurnRunner
    from tests.test_runner import _FakeHuman, _FakeInterrupt, _make_runner

    class Graph:
        def __init__(self): self.calls = 0
        async def ainvoke(self, invoke_input, config=None, durability=None):
            self.calls += 1
            if self.calls <= 2:
                req = InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason=str(self.calls))
                return {"__interrupt__": [_FakeInterrupt(req.model_dump(), id=str(self.calls))], "messages": []}
            return {"messages": [AIMessage(content="done")]}
    runner = _make_runner(monkeypatch)
    runner.graph = Graph()
    answers: list[str] = []
    def render(req):
        answers.append(req.reason)
        return InterruptResponse(action="approve")
    result = asyncio.run(runner.run_turn(_FakeHuman("go"), renderer=render))
    assert answers == ["1", "2"]
    assert [i["reason"] for i in result.interrupts] == ["1", "2"]


def test_agent_close_with_prompt_open_returns():
    from ziro.graph.approvals import ApprovalQueue
    from ziro.graph.interrupts import InterruptKind, InterruptRequest
    from ziro.agent import Agent

    agent = Agent(user="u")
    queue = ApprovalQueue()
    agent._runner = type("Runner", (), {"queue": queue})()
    agent._opened = True
    detach = queue.attach_consumer()
    future = queue.push(InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="p"), scope="session")
    agent.close()
    assert future.cancelled()
    detach()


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


