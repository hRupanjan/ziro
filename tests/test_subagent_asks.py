from __future__ import annotations

import asyncio
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from ziro.graph.approvals import ApprovalQueue, make_ask_human
from ziro.graph.approvals import consume
from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, WaitClock


def _request() -> InterruptRequest:
    return InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="needs approval")


def test_child_ask_reaches_queue_labelled():
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from ziro.core.agent_models import ToolPolicy
    from ziro.tools.registry import ToolRegistry

    ran: list[str] = []

    class ChildGraph:
        async def ainvoke(self, _state, config, **_kwargs):
            answer = await asyncio.wrap_future(config["configurable"]["ask_human"].push(_request()))
            if answer.action == "allow":
                ran.append("tool")
            return {"messages": [HumanMessage("task"), AIMessage("finished")]}

    profile = SimpleNamespace(
        agent_id="tester", name="tester", description="", model=None, enabled=True, skills=[],
        load_tool_policy=lambda: ToolPolicy(), load_compaction_config=lambda: None,
        load_retry_config=lambda: None,
    )
    old_profile, old_graph = orch.get_subagent_profile, orch.get_child_graph
    orch.get_subagent_profile = lambda _agent_id: profile
    orch.get_child_graph = lambda *_args, **_kwargs: ChildGraph()

    async def run() -> tuple[object, ApprovalQueue]:
        queue = ApprovalQueue()
        ask = make_ask_human(queue, scope="turn:root", depth=0, lineage=())
        config: RunnableConfig = {"configurable": {"thread_id": "root", "user_id": "u", "agent_id": "default",
                                                   "ask_human": ask}}
        context = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None, registry=ToolRegistry())

        def render(req: InterruptRequest) -> InterruptResponse:
            seen.append(req)
            return InterruptResponse(action="allow", source="human")

        consumer = asyncio.create_task(consume(queue, render))
        try:
            while queue.consumers == 0:
                await asyncio.sleep(0)
            result = await orch.run_subagent("tester", "task", state={"subagent_runs": []},
                                             config=config, spawn_ctx=context, policy=SpawnPolicy())
        finally:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)
        return result, queue

    seen: list[InterruptRequest] = []
    try:
        result, _queue = asyncio.run(run())
    finally:
        orch.get_subagent_profile, orch.get_child_graph = old_profile, old_graph
    assert seen[0].reason.startswith("[tester, depth 1]")
    assert ran == ["tool"]
    assert result.status == "completed"


def test_grandchild_request_keeps_label():
    queue = ApprovalQueue()
    detach = queue.attach_consumer()
    ask = make_ask_human(queue, scope="turn:t", depth=0, lineage=())
    child = ask.child("tester", "r1", 1)
    grandchild = child.child("solver", "r2", 2)
    grandchild.push(_request())
    pending = queue.next()
    assert pending is not None
    assert pending.req.reason.startswith("[solver, depth 2]")
    assert pending.req.payload["child"] == {"agent_id": "solver", "run_id": "r2", "depth": 2}
    assert pending.lineage == ("r1", "r2")
    detach()


def test_request_limit_denies_after_max():
    queue = ApprovalQueue()
    ask = make_ask_human(queue, scope="turn:t", depth=0, lineage=())
    child = ask.child("tester", "r1", 1, max_requests=1)
    first = child.push(_request()).result()
    second = child.push(_request()).result()
    assert first.action == "deny"
    assert second.action == "deny"
    assert second.source == "policy"


def test_wait_clock_pauses_ancestors():
    async def run() -> None:
        parent = WaitClock()
        child = WaitClock(parent)
        child.open()
        assert child.open_waits == 1 and parent.open_waits == 1
        child.close()
        assert child.open_waits == 0 and parent.open_waits == 0
        await asyncio.sleep(0)

    asyncio.run(run())


def test_wait_clock_closed_loop_does_not_break_ancestor_update():
    async def make_clocks():
        parent = WaitClock()
        child = WaitClock(parent)
        return parent, child

    parent, child = asyncio.run(make_clocks())
    child.open()
    assert child.open_waits == 1
    assert parent.open_waits == 1


def test_forked_run_wait_does_not_count_toward_timeout():
    import ziro.subagents.orchestrator as orch

    async def run():
        clock = WaitClock()

        async def child():
            clock.open()
            await asyncio.sleep(0.05)
            clock.close()

        bg = orch.BackgroundSubagent(child(), "forked", wait_clock=clock)
        timed_out = await orch.await_with_wait_clock(bg, 0.01)
        assert not timed_out
        await bg.wait()

    asyncio.run(run())


def test_skill_fork_wait_excludes_approval_time(monkeypatch):
    from ziro.subagents import fork
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from ziro.tools.registry import ToolRegistry

    clock = None

    async def child():
        clock.open()
        await asyncio.sleep(0.05)
        clock.close()
        return orch.SubagentRunResult(run_id="fork-run", agent_id="tester", status="completed", summary="ok")

    bg = None

    def start(*_args, **_kwargs):
        nonlocal clock, bg
        clock = WaitClock()
        bg = orch.BackgroundSubagent(child(), "fork-run", detached=False, wait_clock=clock)
        return "fork-handle"

    monkeypatch.setattr(fork, "_child", lambda *_args: ("tester", {}))
    monkeypatch.setattr(fork, "_is_allowed_child", lambda *_args: True)
    monkeypatch.setattr(fork, "default_subagent_library", lambda: object())
    monkeypatch.setattr(fork, "_ForkLibrary", lambda base, _extra: base)
    monkeypatch.setattr(fork, "_note_skill_run", lambda *_args: None)
    monkeypatch.setattr(fork, "count_thread_spawns", lambda _thread: 0)
    monkeypatch.setattr(fork, "start_background_subagent", start)
    monkeypatch.setattr(fork, "get_background_subagent", lambda *_args: bg)
    monkeypatch.setattr(fork, "drop_background_subagent", lambda *_args: None)

    inv = SimpleNamespace(name="macro", frontmatter=SimpleNamespace(
        model=None, effort=None, disallowed_tools=(), agent=None, background=False,
    ))
    parent_profile = SimpleNamespace(
        load_subagent_policy=lambda: SpawnPolicy(timeout_s=0.01),
    )
    context = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None,
                            registry=ToolRegistry(), subagents=object())
    outcome = asyncio.run(fork._run_skill_fork(
        inv, "task", context, {"configurable": {"thread_id": "root"}}, parent_profile,
        {"subagent_runs": []},
    ))
    assert outcome.result is not None
    assert outcome.result.status == "completed"


def test_background_child_asks_through_queue(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from ziro.core.agent_models import ToolPolicy
    from ziro.tools.registry import ToolRegistry

    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)

    class Graph:
        async def ainvoke(self, _state, config, **_kwargs):
            await asyncio.wrap_future(config["configurable"]["ask_human"].push(_request()))
            return {"messages": [HumanMessage("task"), AIMessage("done")]}

    monkeypatch.setattr(orch, "get_child_graph", lambda *_args, **_kwargs: Graph())

    async def run() -> None:
        queue = ApprovalQueue()
        ask = make_ask_human(queue, scope="turn:root", depth=0, lineage=())
        config: RunnableConfig = {"configurable": {"thread_id": "root", "ask_human": ask}}
        context = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None,
                               registry=ToolRegistry())
        shown, answer = asyncio.Event(), asyncio.Event()

        async def render(_req):
            shown.set()
            await answer.wait()
            return InterruptResponse(action="allow", source="human")

        consumer = asyncio.create_task(consume(queue, render))
        while queue.consumers == 0:
            await asyncio.sleep(0)
        handle = orch.start_background_subagent(
            "tester", "task", state={"subagent_runs": []}, config=config,
            spawn_ctx=context, policy=SpawnPolicy(background="always"), detached=True,
        )
        await asyncio.wait_for(shown.wait(), timeout=2)
        pending = queue.current()
        assert pending is not None and pending.scope.startswith("run:")
        bg = orch.get_background_subagent("root", handle)
        assert bg is not None and bg.status == "running"
        answer.set()
        await bg.wait()
        assert bg.result is not None and bg.result.status == "completed"
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        orch.close_subagent_bg("root")

    asyncio.run(run())


def test_stop_cancels_items_and_leaves_no_child_thread(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from ziro.core.agent_models import ToolPolicy
    from ziro.tools.registry import ToolRegistry

    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)
    seen_threads: list[str] = []

    class Saver:
        def __init__(self):
            self.deleted: list[str] = []

        async def adelete_thread(self, thread_id):
            self.deleted.append(thread_id)

    class Graph:
        async def ainvoke(self, _state, config, **_kwargs):
            seen_threads.append(config["configurable"]["thread_id"])
            await asyncio.wrap_future(config["configurable"]["ask_human"].push(_request()))
            return {"messages": [HumanMessage("task"), AIMessage("unexpected completion")]}

    monkeypatch.setattr(orch, "get_child_graph", lambda *_args, **_kwargs: Graph())

    async def run() -> None:
        queue = ApprovalQueue()
        detach = queue.attach_consumer()
        saver = Saver()
        config: RunnableConfig = {"configurable": {"thread_id": "root", "ask_human": make_ask_human(
            queue, scope="turn:root", depth=0, lineage=())}}
        handle = orch.start_background_subagent(
            "tester", "task", state={"subagent_runs": []}, config=config,
            spawn_ctx=SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=saver,
                                   registry=ToolRegistry()),
            policy=SpawnPolicy(background="always"), detached=True,
        )
        deadline = asyncio.get_running_loop().time() + 2
        while len(queue) == 0 and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0)
        pending = queue.next()
        other_future = config["configurable"]["ask_human"].child(
            "other", "other-run", 1).push(_request())
        bg = orch.get_background_subagent("root", handle)
        assert pending is not None and bg is not None
        assert orch.kill_background_subagent("root", handle)
        await asyncio.gather(bg._task, return_exceptions=True)
        assert pending.future.cancelled()
        assert not other_future.cancelled()
        assert saver.deleted == [seen_threads[0]]
        assert orch.get_background_subagent("root", handle) is None
        detach()
        queue.cancel_runs({"other-run"})
        orch.close_subagent_bg("root")

    asyncio.run(run())


def test_dispatched_children_ask_one_at_a_time(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from ziro.core.agent_models import ToolPolicy
    from ziro.tools.registry import ToolRegistry

    profiles = {
        name: SimpleNamespace(agent_id=name, name=name, description="", model=None,
                              enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
        for name in ("tester", "solver")
    }
    monkeypatch.setattr(orch, "get_subagent_profile", lambda agent_id: profiles[agent_id])
    second_pushed = asyncio.Event()

    class Graph:
        async def ainvoke(self, _state, config, **_kwargs):
            agent_id = config["configurable"]["agent_id"]
            if agent_id == "solver":
                await first_pushed.wait()
            req = _request().model_copy(update={"reason": agent_id})
            future = config["configurable"]["ask_human"].push(req)
            if agent_id == "tester":
                first_pushed.set()
            else:
                second_pushed.set()
            await asyncio.wrap_future(future)
            return {"messages": [HumanMessage("task"), AIMessage("done")]}

    first_pushed = asyncio.Event()
    monkeypatch.setattr(orch, "get_child_graph", lambda *_args, **_kwargs: Graph())

    async def run() -> None:
        queue = ApprovalQueue()
        detach = queue.attach_consumer()
        config: RunnableConfig = {"configurable": {"thread_id": "root", "ask_human": make_ask_human(
            queue, scope="turn:root", depth=0, lineage=())}}
        context = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None,
                               registry=ToolRegistry())
        runs = asyncio.create_task(orch.run_subagents(
            [{"agent_id": "tester", "task": "a"}, {"agent_id": "solver", "task": "b"}],
            state={"subagent_runs": []}, config=config, spawn_ctx=context,
            policy=SpawnPolicy(max_depth=1),
        ))
        deadline = asyncio.get_running_loop().time() + 2
        while queue.current() is None and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0)
        first = queue.next()
        assert first is not None and first.req.reason.startswith("[tester,")
        await asyncio.wait_for(second_pushed.wait(), timeout=2)
        assert len(queue) == 2
        assert queue.current() is first
        queue.answer(first.seq, InterruptResponse(action="allow", source="human"))
        second = queue.next()
        assert second is not None and second.req.reason.startswith("[solver,")
        queue.answer(second.seq, InterruptResponse(action="allow", source="human"))
        results = await runs
        assert [result.status for result in results] == ["completed", "completed"]
        detach()

    asyncio.run(run())


def test_grandchild_wait_pauses_parent_spawn_clock():
    async def run() -> None:
        parent = WaitClock()
        child = WaitClock(parent)
        grandchild = WaitClock(child)
        grandchild.open()
        await asyncio.sleep(0.03)
        assert parent.running(asyncio.get_running_loop().time()) < 0.01
        grandchild.close()
        await asyncio.sleep(0.02)
        assert parent.running(asyncio.get_running_loop().time()) >= 0.015

    asyncio.run(run())


def test_real_grandchild_clock_pauses_parent_spawn_clock(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from ziro.core.agent_models import ToolPolicy
    from ziro.tools.registry import ToolRegistry

    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)
    spawn_ctx = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None,
                             registry=ToolRegistry())
    clocks = []
    session_ids = []
    child_threads = []

    class GrandchildGraph:
        async def ainvoke(self, _state, _config, **_kwargs):
            return {"messages": [HumanMessage("task"), AIMessage("done")]}

    class ChildGraph:
        async def ainvoke(self, _state, child_config, **_kwargs):
            child_cfg = child_config["configurable"]
            session_ids.append(child_cfg.get("session_id"))
            child_threads.append(child_cfg["thread_id"])
            handle = orch.start_background_subagent(
                "solver", "grandchild", state={"subagent_runs": []}, config=child_config,
                spawn_ctx=spawn_ctx, policy=policy, detached=True,
            )
            bg = orch.get_background_subagent(child_cfg["thread_id"], handle)
            assert bg is not None
            clocks.append(bg.wait_clock)
            await bg.wait()
            return {"messages": [HumanMessage("task"), AIMessage("done")]}

    def build(agent_id, *_args, **_kwargs):
        return ChildGraph() if agent_id == "tester" else GrandchildGraph()

    monkeypatch.setattr(orch, "get_child_graph", build)
    policy = SpawnPolicy(max_depth=2, background="always")

    async def run():
        handle = orch.start_background_subagent(
            "tester", "child", state={"subagent_runs": []},
            config={"configurable": {"thread_id": "root"}}, spawn_ctx=spawn_ctx,
            policy=policy, detached=True,
        )
        bg = orch.get_background_subagent("root", handle)
        assert bg is not None
        parent_clock = bg.wait_clock
        await bg.wait()
        assert clocks and clocks[0] is not None
        assert clocks[0].parent is parent_clock
        assert session_ids == ["root"]
        orch.close_subagent_bg("root")
        for child_thread in child_threads:
            orch.close_subagent_bg(child_thread)

    asyncio.run(run())


def test_waiting_does_not_count_toward_timeout(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from langchain_core.messages import ToolMessage
    from ziro.core.agent_models import ToolPolicy
    from ziro.subagents.tool import make_subagent_tools
    from ziro.tools.registry import ToolRegistry

    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)

    class Graph:
        async def ainvoke(self, _state, config, **_kwargs):
            await asyncio.wrap_future(config["configurable"]["ask_human"].push(_request()))
            return {"messages": [HumanMessage("task"), AIMessage("finished")]}

    monkeypatch.setattr(orch, "get_child_graph", lambda *_args, **_kwargs: Graph())

    async def run() -> None:
        queue = ApprovalQueue()
        shown = asyncio.Event()

        async def render(_req):
            shown.set()
            await asyncio.sleep(1)
            return InterruptResponse(action="allow", source="human")

        consumer = asyncio.create_task(consume(queue, render))
        context = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None,
                               registry=ToolRegistry())
        policy = SpawnPolicy(timeout_s=0.5, background="never")
        spawn = next(tool for tool in make_subagent_tools(context, policy) if tool.name == "spawn_subagent")
        config = {"configurable": {"thread_id": "root", "interactive": True,
                                   "ask_human": make_ask_human(queue, scope="turn:root", depth=0, lineage=())}}
        call = asyncio.create_task(spawn.ainvoke({
            "type": "tool_call", "name": "spawn_subagent", "id": "call",
            "args": {"agent_id": "tester", "task": "task", "state": {}, "config": config},
        }, config=config))
        try:
            await asyncio.wait_for(shown.wait(), timeout=2)
            result = await call
            messages = result.update["messages"]
            assert isinstance(messages[0], ToolMessage)
            assert "finished" in messages[0].content
        finally:
            if not call.done():
                call.cancel()
            consumer.cancel()
            await asyncio.gather(call, consumer, return_exceptions=True)
            orch.close_subagent_bg("root")

    asyncio.run(run())


def test_timeout_loop_does_not_spin_after_deadline(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from ziro.core.agent_models import ToolPolicy
    from ziro.subagents.tool import make_subagent_tools
    from ziro.tools.registry import ToolRegistry

    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)

    class Graph:
        async def ainvoke(self, _state, _config, **_kwargs):
            await asyncio.sleep(1)
            return {"messages": [HumanMessage("task"), AIMessage("late")]}

    monkeypatch.setattr(orch, "get_child_graph", lambda *_args, **_kwargs: Graph())
    checks = 0
    real_running = orch.WaitClock.running

    def counted(clock, now):
        nonlocal checks
        checks += 1
        return real_running(clock, now)

    monkeypatch.setattr(orch.WaitClock, "running", counted)

    async def run():
        queue = ApprovalQueue()
        policy = SpawnPolicy(timeout_s=0.02, background="never")
        context = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None,
                               registry=ToolRegistry())
        spawn = next(tool for tool in make_subagent_tools(context, policy) if tool.name == "spawn_subagent")
        config = {"configurable": {"thread_id": "root", "interactive": True,
                                   "ask_human": make_ask_human(queue, scope="turn:root", depth=0, lineage=())}}
        return await spawn.ainvoke({
            "type": "tool_call", "name": "spawn_subagent", "id": "call",
            "args": {"agent_id": "tester", "task": "task", "state": {}, "config": config},
        }, config=config)

    result = asyncio.run(run())
    assert "was cancelled" in result.update["messages"][0].content
    assert checks <= 2
    orch.close_subagent_bg("root")


def test_deny_keeps_child_running(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from ziro.core.agent_models import ToolPolicy
    from ziro.tools.registry import ToolRegistry

    finished: list[str] = []

    class Graph:
        async def ainvoke(self, _state, config, **_kwargs):
            response = await asyncio.wrap_future(config["configurable"]["ask_human"].push(_request()))
            assert response.action == "deny"
            finished.append("continued")
            return {"messages": [HumanMessage("task"), AIMessage("continued after deny")]}

    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)
    monkeypatch.setattr(orch, "get_child_graph", lambda *_args, **_kwargs: Graph())

    async def run():
        queue = ApprovalQueue()
        consumer = asyncio.create_task(consume(
            queue, lambda _req: InterruptResponse(action="deny", source="human")))
        while queue.consumers == 0:
            await asyncio.sleep(0)
        try:
            return await orch.run_subagent(
                "tester", "task", state={"subagent_runs": []},
                config={"configurable": {"thread_id": "root", "ask_human": make_ask_human(
                    queue, scope="turn:root", depth=0, lineage=())}},
                spawn_ctx=SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None,
                                       registry=ToolRegistry()),
                policy=SpawnPolicy(),
            )
        finally:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)

    result = asyncio.run(run())
    assert result.status == "completed"
    assert finished == ["continued"]


def test_raw_interrupt_in_child_tool_is_routed(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from langgraph.types import Command, Interrupt
    from ziro.core.agent_models import ToolPolicy
    from ziro.tools.registry import ToolRegistry

    seen: list[InterruptRequest] = []
    resumed: list[dict] = []
    req = _request()

    class Graph:
        async def ainvoke(self, value, _config, **_kwargs):
            if isinstance(value, Command):
                resumed.append(value.resume["raw-call"])
                return {"messages": [HumanMessage("task"), AIMessage("done")]}
            return {"__interrupt__": [Interrupt(value=req.model_dump(), id="raw-call")]}

    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)
    monkeypatch.setattr(orch, "get_child_graph", lambda *_args, **_kwargs: Graph())

    async def run():
        queue = ApprovalQueue()
        def render(request):
            seen.append(request)
            return InterruptResponse(action="allow", source="human")
        consumer = asyncio.create_task(consume(queue, render))
        while queue.consumers == 0:
            await asyncio.sleep(0)
        try:
            result = await orch.run_subagent(
                "tester", "task", state={"subagent_runs": []},
                config={"configurable": {"thread_id": "root", "ask_human": make_ask_human(
                    queue, scope="turn:root", depth=0, lineage=())}},
                spawn_ctx=SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=object(),
                                       registry=ToolRegistry()),
                policy=SpawnPolicy(),
            )
            return result
        finally:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)

    result = asyncio.run(run())
    assert result.status == "completed"
    assert seen[0].reason.startswith("[tester, depth 1]")
    assert resumed[0]["action"] == "allow"


def test_child_without_checkpointer_raw_interrupt_denied_with_note(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from langgraph.types import Command, Interrupt
    from ziro.core.agent_models import ToolPolicy
    from ziro.tools.registry import ToolRegistry

    resumed: list[dict] = []

    class Graph:
        async def ainvoke(self, value, _config, **_kwargs):
            if isinstance(value, Command):
                resumed.append(value.resume["raw-call"])
                return {"messages": [HumanMessage("task"), AIMessage("denied")]}
            return {"__interrupt__": [Interrupt(value=_request().model_dump(), id="raw-call")]}

    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)
    monkeypatch.setattr(orch, "get_child_graph", lambda *_args, **_kwargs: Graph())

    result = asyncio.run(orch.run_subagent(
        "tester", "task", state={"subagent_runs": []}, config={"configurable": {"thread_id": "root"}},
        spawn_ctx=SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None,
                               registry=ToolRegistry()), policy=SpawnPolicy(),
    ))
    assert resumed == []
    assert result.status == "completed"
    assert "answered automatically with 'deny'" in result.summary


def test_real_graph_without_checkpointer_raw_interrupt_denied_with_note(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langchain_core.tools import tool
    from langgraph.store.memory import InMemoryStore
    from langgraph.types import interrupt
    from ziro.core.agent_models import ToolPolicy
    from ziro.graph.graph import build_graph
    from ziro.permissions.models import PermissionPolicy
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig
    from ziro.tools.registry import ToolRegistry

    @tool
    def pause_for_approval() -> str:
        """Pause with a raw LangGraph interrupt."""
        interrupt(_request().model_dump())
        return "resumed"

    class Model:
        def bind_tools(self, *_args, **_kwargs):
            return self

        def with_retry(self, *_args, **_kwargs):
            return self

        def invoke(self, messages, *_args, **_kwargs):
            if any(getattr(message, "tool_calls", None) for message in messages):
                return AIMessage("done")
            return AIMessage("", tool_calls=[{
                "name": "pause_for_approval", "args": {}, "id": "raw-call",
            }])

        async def ainvoke(self, messages, *_args, **_kwargs):
            return self.invoke(messages)

    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)
    store = InMemoryStore()
    graph = build_graph(
        Model(), store, None,
        profile=SpecProfile(AgentSpec(
            name="tester", tools=ToolConfig(core=(pause_for_approval,)),
            permissions=PermissionPolicy(default_action="allow"),
        )),
    )
    monkeypatch.setattr(orch, "get_child_graph", lambda *_args, **_kwargs: graph)
    registry = ToolRegistry()
    registry.register(pause_for_approval, "custom")

    result = asyncio.run(orch.run_subagent(
        "tester", "task", state={"subagent_runs": []},
        config={"configurable": {"thread_id": "root", "provider": "openrouter"}},
        spawn_ctx=SpawnContext(llm=object(), store=store, checkpointer=None,
                               registry=registry, parent_core=["custom:pause_for_approval"]),
        policy=SpawnPolicy(),
    ))
    assert result.status == "completed"
    assert "answered automatically with 'deny'" in result.summary


def test_raw_interrupt_notes_are_deduplicated_by_action(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from langgraph.types import Command, Interrupt
    from ziro.core.agent_models import ToolPolicy
    from ziro.tools.registry import ToolRegistry

    class Graph:
        def __init__(self):
            self.resumes = 0

        async def ainvoke(self, value, _config, **_kwargs):
            if isinstance(value, Command):
                self.resumes += 1
                if self.resumes == 2:
                    return {"messages": [HumanMessage("task"), AIMessage("finished")]}
            return {"__interrupt__": [Interrupt(value=_request().model_dump(), id=f"raw-{self.resumes}")]}

    graph = Graph()
    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)
    monkeypatch.setattr(orch, "get_child_graph", lambda *_args, **_kwargs: graph)
    result = asyncio.run(orch.run_subagent(
        "tester", "task", state={"subagent_runs": []}, config={"configurable": {"thread_id": "root"}},
        spawn_ctx=SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=object(),
                               registry=ToolRegistry()),
        policy=SpawnPolicy(),
    ))
    assert graph.resumes == 2
    assert result.summary.count("answered automatically with 'deny'") == 1


def test_dash_p_child_answer_carries_note(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from ziro.core.agent_models import ToolPolicy
    from ziro.tools.registry import ToolRegistry

    class Graph:
        async def ainvoke(self, _state, config, **_kwargs):
            await asyncio.wrap_future(config["configurable"]["ask_human"].push(_request()))
            return {"messages": [HumanMessage("task"), AIMessage("done")]}

    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)
    monkeypatch.setattr(orch, "get_child_graph", lambda *_args, **_kwargs: Graph())
    queue = ApprovalQueue(default=lambda _req: InterruptResponse(action="allow", source="policy"))
    result = asyncio.run(orch.run_subagent(
        "tester", "task", state={"subagent_runs": []},
        config={"configurable": {"thread_id": "root", "interactive": True,
                                 "ask_human": make_ask_human(queue, scope="turn:root", depth=0, lineage=())}},
        spawn_ctx=SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None,
                               registry=ToolRegistry()), policy=SpawnPolicy(),
    ))
    assert "answered automatically with 'allow'; no one was asked" in result.summary


def test_no_failover_after_child_tool_raises(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langchain_core.messages import ToolMessage
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore
    from ziro.core.agent_models import ToolPolicy
    from ziro.permissions.models import PermissionPolicy
    from ziro.subagents.models import SubagentModelDefault
    from ziro.spec import AgentSpec, ToolConfig
    from ziro.tools.registry import ToolRegistry
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile

    effects: list[str] = []

    @tool
    def effect(target: str) -> str:
        """Apply an external effect."""
        effects.append(target)
        raise RuntimeError("tool failed after applying effect")

    profile = SimpleNamespace(
        agent_id="tester", name="tester", description="", model=None, enabled=True, skills=[],
        load_tool_policy=lambda: ToolPolicy(core_tools=["custom:effect"]),
    )
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)
    store = InMemoryStore()
    compiled: list[object] = []

    class Model:
        def bind_tools(self, *_args, **_kwargs):
            return self

        def with_retry(self, *_args, **_kwargs):
            return self

        def invoke(self, messages, *_args, **_kwargs):
            if any(isinstance(message, ToolMessage) for message in messages):
                raise RuntimeError("provider failed after a tool")
            return AIMessage("", tool_calls=[{
                "name": "effect", "args": {"target": "once"}, "id": "child-call",
            }])

        async def ainvoke(self, messages, *_args, **_kwargs):
            return self.invoke(messages)

    def build(*_args, **_kwargs):
        spec = AgentSpec(
            name="tester", tools=ToolConfig(core=(effect,)),
            permissions=PermissionPolicy(default_action="allow", dangerous_default_deny=[]),
        )
        graph = build_graph(Model(), store, InMemorySaver(), profile=SpecProfile(spec))
        compiled.append(graph)
        return graph

    monkeypatch.setattr(orch, "get_child_graph", build)
    policy = SpawnPolicy(model_defaults={
        "tester": {"openrouter": SubagentModelDefault(model=["model-one", "model-two"])}
    })
    registry = ToolRegistry()
    registry.register(effect, "custom")

    async def run():
        return await orch.run_subagent(
            "tester", "task", state={"subagent_runs": []},
            config={"configurable": {"thread_id": "root", "provider": "openrouter"}},
            spawn_ctx=SpawnContext(llm=object(), store=store, checkpointer=None,
                                   registry=registry, parent_core=["custom:effect"]),
            policy=policy,
        )

    result = asyncio.run(run())
    assert result.status == "error"
    assert effects == ["once"]
    assert len(compiled) == 1


def test_no_failover_after_wait(monkeypatch):
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from ziro.core.agent_models import ToolPolicy
    from ziro.subagents.models import SubagentModelDefault
    from ziro.tools.registry import ToolRegistry

    profile = SimpleNamespace(agent_id="tester", name="tester", description="", model=None,
                               enabled=True, skills=[], load_tool_policy=lambda: ToolPolicy())
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _agent_id: profile)
    graphs: list[object] = []

    class Graph:
        async def ainvoke(self, _state, config, **_kwargs):
            await asyncio.wrap_future(config["configurable"]["ask_human"].push(_request()))
            raise RuntimeError("provider failed after approval")

    def build(*_args, **_kwargs):
        graph = Graph()
        graphs.append(graph)
        return graph

    monkeypatch.setattr(orch, "get_child_graph", build)
    policy = SpawnPolicy(model_defaults={
        "tester": {"openrouter": SubagentModelDefault(model=["model-one", "model-two"])}
    })

    async def run():
        queue = ApprovalQueue()
        consumer = asyncio.create_task(consume(
            queue, lambda _req: InterruptResponse(action="allow", source="human")))
        while queue.consumers == 0:
            await asyncio.sleep(0)
        try:
            return await orch.run_subagent(
                "tester", "task", state={"subagent_runs": []},
                config={"configurable": {"thread_id": "root", "provider": "openrouter",
                                         "ask_human": make_ask_human(queue, scope="turn:root",
                                                                     depth=0, lineage=())}},
                spawn_ctx=SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None,
                                       registry=ToolRegistry()),
                policy=policy,
            )
        finally:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)

    result = asyncio.run(run())
    assert result.status == "error"
    assert len(graphs) == 1
