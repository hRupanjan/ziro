"""Queue-backed prompts stay in the tool node instead of becoming interrupts."""

from __future__ import annotations

import asyncio

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from ziro.graph.approvals import ApprovalQueue, make_ask_human, consume
from ziro.graph.interrupts import InterruptResponse
from ziro.permissions.models import PermissionPolicy


def _graph(policy: PermissionPolicy, toolset: tuple, *, hook_runner=None):
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    class Model:
        def bind_tools(self, *args, **kwargs):
            return self

        def with_retry(self, *args, **kwargs):
            return self

        def invoke(self, messages, *args, **kwargs):
            if any(isinstance(m, ToolMessage) for m in messages):
                return AIMessage("done")
            calls = [{"name": t.name, "args": args, "id": ident}
                     for t, args, ident in toolset]
            return AIMessage("", id="ai-round", tool_calls=calls)

        async def ainvoke(self, messages, *args, **kwargs):
            return self.invoke(messages)

    spec = AgentSpec(name="test", tools=ToolConfig(core=tuple(t for t, _, _ in toolset)), permissions=policy)
    store = InMemoryStore()
    return build_graph(Model(), store, InMemorySaver(), profile=SpecProfile(spec), hook_runner=hook_runner), store


def _config(queue: ApprovalQueue):
    return {"configurable": {"thread_id": "t1", "user_id": "u", "agent_id": "test",
                              "ask_human": make_ask_human(queue, scope="turn:t1", depth=0, lineage=())}}


def test_allow_then_deny_waits_in_place():
    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append("deploy")
        return "deployed"

    @tool
    def wipe(target: str) -> str:
        """Wipe."""
        ran.append("wipe")
        return "wiped"

    async def scenario():
        queue = ApprovalQueue()
        answers = iter(["allow", "deny"])
        async def render(req):
            return InterruptResponse(action=next(answers))
        consumer = asyncio.create_task(consume(queue, render))
        graph, _ = _graph(PermissionPolicy(ask=["custom:*"]),
                          ((deploy, {"target": "prod"}, "c1"), (wipe, {"target": "prod"}, "c2")))
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, _config(queue))
        assert not out.get("__interrupt__")
        assert ran == ["deploy"]
        assert not (await graph.aget_state(_config(queue))).interrupts
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
    asyncio.run(scenario())


def test_no_ask_human_uses_interrupt():
    """Hosts that do not opt into the queue retain standard LangGraph interrupts."""
    from ziro.graph.interrupts import InterruptRequest, InterruptResponse, resume_value
    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append("deploy")
        return "deployed"

    async def scenario():
        graph, _ = _graph(PermissionPolicy(ask=["custom:*"]), ((deploy, {"target": "prod"}, "c1"),))
        cfg = {"configurable": {"thread_id": "fallback", "user_id": "u", "agent_id": "test"}}
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        assert out.get("__interrupt__")
        item = out["__interrupt__"][0]
        answer = resume_value(InterruptRequest(**item.value), InterruptResponse(action="allow"))
        out = await graph.ainvoke(Command(resume={item.id: answer}), cfg)
        assert ran == ["deploy"]
        assert not out.get("__interrupt__")
    asyncio.run(scenario())


def test_planned_call_runs_with_saved_args_without_prompt():
    ran: list[str] = []
    hooks: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append(target)
        return target

    async def scenario():
        queue = ApprovalQueue()
        from ziro.hooks import Hook, HookRegistry, HookRunner
        from ziro.hooks.models import HookDecision, HookEvent
        runner = HookRunner(HookRegistry({}), code_hooks=[Hook(
            HookEvent.pre_tool, fn=lambda _ctx: (hooks.append("pre_tool"), HookDecision())[1])])
        graph, store = _graph(PermissionPolicy(ask=["custom:*"]), ((deploy, {"target": "model"}, "c1"),),
                              hook_runner=runner)
        cfg = _config(queue)
        from langchain_core.messages import AIMessage
        from ziro.graph.journal import CallJournal

        journal = CallJournal.open(store, cfg, [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        journal.planned(journal.gate_key("c1", "deploy"), {"target": "saved"}, None, None)
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        assert not out.get("__interrupt__")
        assert ran == ["saved"] and not hooks

    asyncio.run(scenario())


def test_asked_call_reruns_with_saved_answer():
    ran: list[str] = []
    hooks: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append(target)
        return target

    async def scenario():
        queue = ApprovalQueue()
        from ziro.hooks import Hook, HookRegistry, HookRunner
        from ziro.hooks.models import HookDecision, HookEvent
        runner = HookRunner(HookRegistry({}), code_hooks=[Hook(
            HookEvent.pre_tool, fn=lambda _ctx: (hooks.append("pre_tool"), HookDecision())[1])])
        graph, store = _graph(PermissionPolicy(ask=["custom:*"]), ((deploy, {"target": "prod"}, "c1"),),
                              hook_runner=runner)
        cfg = _config(queue)
        from langchain_core.messages import AIMessage
        from ziro.graph.journal import CallJournal

        journal = CallJournal.open(store, cfg, [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        journal.asked(journal.gate_key("c1", "deploy"), InterruptResponse(action="allow").model_dump())
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        assert not out.get("__interrupt__")
        assert ran == ["prod"] and hooks == ["pre_tool"]
    asyncio.run(scenario())


def test_started_call_is_not_asked_again_after_crash():
    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append(target)
        return target

    async def scenario():
        queue = ApprovalQueue()
        graph, store = _graph(PermissionPolicy(ask=["custom:*"]), ((deploy, {"target": "prod"}, "c1"),))
        cfg = _config(queue)
        from langchain_core.messages import AIMessage
        from ziro.graph.journal import CallJournal

        journal = CallJournal.open(store, cfg, [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        journal.started(journal.key("c1", "deploy"))
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        assert not out.get("__interrupt__")
        assert not ran
        assert any("was running" in str(m.content) for m in out["messages"] if isinstance(m, ToolMessage))
    asyncio.run(scenario())


def test_planned_call_refused_by_new_deny_rule():
    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append(target)
        return target

    async def scenario():
        queue = ApprovalQueue()
        graph, store = _graph(PermissionPolicy(deny=["custom:deploy"]), ((deploy, {"target": "prod"}, "c1"),))
        cfg = _config(queue)
        from langchain_core.messages import AIMessage
        from ziro.graph.journal import CallJournal

        journal = CallJournal.open(store, cfg, [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        journal.planned(journal.gate_key("c1", "deploy"), {"target": "prod"}, None, None)
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        assert not out.get("__interrupt__")
        assert not ran
        assert any(isinstance(m, ToolMessage) and m.status == "error" for m in out["messages"])
    asyncio.run(scenario())


def test_gate_denied_record_is_reused():
    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append(target)
        return target

    async def scenario():
        queue = ApprovalQueue()
        graph, store = _graph(PermissionPolicy(ask=["custom:*"]), ((deploy, {"target": "prod"}, "c1"),))
        cfg = _config(queue)
        from langchain_core.messages import AIMessage
        from ziro.graph.journal import CallJournal

        journal = CallJournal.open(store, cfg, [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        journal.denied(journal.gate_key("c1", "deploy"), "Saved denial")
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        print([m.content for m in out["messages"] if isinstance(m, ToolMessage)])
        assert not out.get("__interrupt__") and not ran
        assert any(isinstance(m, ToolMessage) and m.content == "Saved denial" for m in out["messages"])
    asyncio.run(scenario())


def test_grant_written_while_prompt_open_applies_to_later_calls():
    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append(target)
        return target

    @tool
    def wipe(target: str) -> str:
        """Wipe."""
        ran.append(target)
        return target

    async def scenario():
        queue = ApprovalQueue()
        graph, store = _graph(
            PermissionPolicy(ask=["custom:*"]),
            ((deploy, {"target": "deploy"}, "c1"), (wipe, {"target": "wipe"}, "c2")),
        )
        from ziro.permissions.store import save_durable_grant

        asks = 0
        async def render(_req):
            nonlocal asks
            asks += 1
            save_durable_grant(store, "u", "test", "custom:wipe")
            return InterruptResponse(action="allow")

        consumer = asyncio.create_task(consume(queue, render))
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, _config(queue))
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        assert not out.get("__interrupt__")
        assert asks == 1 and ran == ["deploy", "wipe"]
    asyncio.run(scenario())


def test_gate_records_are_ignored_by_fallback_host():
    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append(target)
        return target

    async def scenario():
        queue = ApprovalQueue()
        graph, store = _graph(PermissionPolicy(ask=["custom:*"]), ((deploy, {"target": "prod"}, "c1"),))
        from langchain_core.messages import AIMessage
        from ziro.graph.journal import CallJournal

        journal = CallJournal.open(store, _config(queue), [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        journal.planned(journal.gate_key("c1", "deploy"), {"target": "saved"}, None, None)
        cfg = {"configurable": {"thread_id": "t1", "user_id": "u", "agent_id": "test"}}
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        assert out.get("__interrupt__") and not ran
    asyncio.run(scenario())


def test_ask_on_event_loop_thread_raises():
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, ask

    async def scenario():
        queue = ApprovalQueue()
        req = InterruptRequest(kind=InterruptKind.HANDOFF, reason="question")
        import pytest
        with pytest.raises(RuntimeError, match="event loop"):
            ask(req, _config(queue))
    asyncio.run(scenario())


def test_notification_fires_per_push_on_queue_path(monkeypatch):
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, ask

    fired: list[bool] = []
    monkeypatch.setattr("ziro.graph.interrupts._fire_notification", lambda _req, **kw: fired.append(kw["dedupe"]))
    queue = ApprovalQueue()
    cfg = _config(queue)
    req = InterruptRequest(kind=InterruptKind.HANDOFF, reason="same prompt")
    ask(req, cfg)
    ask(req, cfg)
    assert fired == [False, False]


def test_raw_interrupt_after_approval_keeps_gate_record():
    attempts: list[str] = []

    @tool
    def confirm(target: str) -> str:
        """Wait for a raw LangGraph resume."""
        from langgraph.types import interrupt

        attempts.append(target)
        return str(interrupt({"target": target}))

    async def scenario():
        queue = ApprovalQueue()
        asks = 0
        async def render(_req):
            nonlocal asks
            asks += 1
            return InterruptResponse(action="allow")

        consumer = asyncio.create_task(consume(queue, render))
        graph, _store = _graph(PermissionPolicy(ask=["custom:*"]), ((confirm, {"target": "prod"}, "c1"),))
        cfg = _config(queue)
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        assert out.get("__interrupt__")
        item = out["__interrupt__"][0]
        out = await graph.ainvoke(Command(resume={item.id: "continue"}), cfg)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        assert not out.get("__interrupt__")
        assert asks == 1 and attempts == ["prod", "prod"]
    asyncio.run(scenario())


def test_fallback_unchanged_with_in_tool_interrupt_after_approval():
    from ziro.graph.interrupts import InterruptRequest, InterruptResponse, resume_value

    ran: list[str] = []

    @tool
    def confirm(target: str) -> str:
        """Wait for an in-tool LangGraph resume."""
        from langgraph.types import interrupt

        ran.append(target)
        return str(interrupt({"target": target}))

    async def scenario():
        graph, _store = _graph(PermissionPolicy(ask=["custom:*"]), ((confirm, {"target": "prod"}, "c1"),))
        cfg = {"configurable": {"thread_id": "fallback", "user_id": "u", "agent_id": "test"}}
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        first = out["__interrupt__"][0]
        out = await graph.ainvoke(Command(resume={
            first.id: resume_value(InterruptRequest(**first.value), InterruptResponse(action="allow"))}), cfg)
        assert out.get("__interrupt__")
        raw = out["__interrupt__"][0]
        out = await graph.ainvoke(Command(resume={raw.id: "continue"}), cfg)
        assert not out.get("__interrupt__") and ran == ["prod", "prod"]
    asyncio.run(scenario())


def test_cancelled_sync_wait_raises_cancellation():
    import pytest
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, ask

    async def scenario():
        queue = ApprovalQueue()
        opened = asyncio.Event()
        never = asyncio.Event()

        async def render(_req):
            opened.set()
            await never.wait()
            return InterruptResponse(action="allow")

        consumer = asyncio.create_task(consume(queue, render))
        caught: list[str] = []

        def wait_for_answer():
            try:
                ask(InterruptRequest(kind=InterruptKind.HANDOFF, reason="stop"), _config(queue))
            except Exception:
                caught.append("caught")

        waiting = asyncio.create_task(asyncio.to_thread(wait_for_answer))
        await opened.wait()
        assert queue.cancel_scope("turn:t1") == 1
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert not caught
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
    asyncio.run(scenario())


def test_planned_git_commit_refused_when_tree_changed(monkeypatch, tmp_path):
    ran: list[str] = []

    @tool
    def run_shell(command: str) -> str:
        """Run a shell command."""
        ran.append(command)
        return "done"

    async def scenario():
        queue = ApprovalQueue()
        graph, store = _graph(PermissionPolicy(allow=["custom:*"]),
                              ((run_shell, {"command": "git commit -m saved"}, "c1"),))
        cfg = _config(queue)
        from langchain_core.messages import AIMessage
        from ziro.graph.journal import CallJournal

        journal = CallJournal.open(store, cfg, [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        journal.planned(journal.gate_key("c1", "run_shell"), {"command": "git commit -m saved"}, None,
                        (str(tmp_path), "before"))
        monkeypatch.setattr("ziro.permissions.git.change_summary", lambda _path: "after")
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        assert not out.get("__interrupt__") and not ran
        assert any(isinstance(m, ToolMessage) and "Call it again" in m.content for m in out["messages"])
    asyncio.run(scenario())


def test_plan_approval_waits_in_place(monkeypatch):
    from pathlib import Path
    from ziro.modes.models import ModeSpec, ModesConfig
    from ziro.modes.tools import make_mode_tools
    import ziro.modes.tools as mode_tools

    monkeypatch.setattr(mode_tools, "save_approved_plan", lambda _plan, workspace=None: Path("approved.md"))

    async def scenario():
        queue = ApprovalQueue()
        rendered: list[str] = []
        modes = ModesConfig(enabled=True, default="plan", modes=[
            ModeSpec(name="plan", preset="readonly", plan_gate=True, exec_mode="normal")])
        plan_tool = make_mode_tools(modes)[0]

        async def render(_req):
            rendered.append("plan")
            return InterruptResponse(action="approve")

        consumer = asyncio.create_task(consume(queue, render))
        await asyncio.sleep(0)
        cfg = {"configurable": {"ask_human": make_ask_human(
            queue, scope="turn:t1", depth=0, lineage=()), "mode": "plan", "thread_id": ""}}
        result = await asyncio.to_thread(plan_tool.func, plan="Deploy safely", config=cfg)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        assert "Plan approved" in str(result), rendered
    asyncio.run(scenario())


def test_allow_always_saved_at_once_on_queue_path():
    from ziro.permissions.store import load_durable_grants

    store_ref: list[InMemoryStore | None] = [None]
    seen: list[set[str]] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        store = store_ref[0]
        assert store is not None
        seen.append(load_durable_grants(store, "u", "test"))
        return target

    async def scenario():
        queue = ApprovalQueue()
        graph, store = _graph(PermissionPolicy(ask=["custom:*"]), ((deploy, {"target": "prod"}, "c1"),))
        store_ref[0] = store

        async def render(_req):
            return InterruptResponse(action="allow_always")

        consumer = asyncio.create_task(consume(queue, render))
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, _config(queue))
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        assert not out.get("__interrupt__") and seen == [{"custom:deploy"}]
    asyncio.run(scenario())


def test_ask_user_question_waits_in_place():
    from ziro.clarify.tools import make_clarify_tools

    async def scenario():
        question_tool = make_clarify_tools()[0]
        questions = [{"header": "Target", "question": "Where?", "options": [
            {"label": "A"}, {"label": "B"}]}]
        queue = ApprovalQueue()
        graph, _store = _graph(PermissionPolicy(), ((question_tool, {"questions": questions}, "c1"),))
        async def render(_req):
            return InterruptResponse(action="answered", payload={"answers": {"Target": ["B"]}})
        consumer = asyncio.create_task(consume(queue, render))
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, _config(queue))
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        assert not out.get("__interrupt__")
        assert any(isinstance(m, ToolMessage) and "Target: B" in m.content for m in out["messages"])
    asyncio.run(scenario())


def test_handoff_waits_in_place_and_has_no_started_record():
    from ziro.handoff.tools import make_handoff_tools
    from langchain_core.messages import AIMessage
    from ziro.graph.journal import CallJournal

    async def scenario():
        queue = ApprovalQueue()
        opened = asyncio.Event()
        release = asyncio.Event()
        graph, store = _graph(PermissionPolicy(), ((make_handoff_tools()[0], {"reason": "Need judgment"}, "c1"),))

        async def render(_req):
            opened.set()
            await release.wait()
            return InterruptResponse(action="Proceed with staging")

        consumer = asyncio.create_task(consume(queue, render))
        cfg = _config(queue)
        running = asyncio.create_task(graph.ainvoke({"messages": [HumanMessage("go")]}, cfg))
        await opened.wait()
        journal = CallJournal.open(store, cfg, [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        assert journal.entry(journal.key("c1", "request_handoff")) is None
        release.set()
        out = await running
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        assert not out.get("__interrupt__")
        assert any(isinstance(m, ToolMessage) and "Proceed with staging" in m.content for m in out["messages"])
    asyncio.run(scenario())


def test_prompt_tool_and_normal_tool_keep_independent_run_records():
    import threading
    from langchain_core.messages import AIMessage
    from ziro.graph.journal import CallJournal
    from ziro.handoff.tools import make_handoff_tools

    started = threading.Event()
    release = threading.Event()

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        started.set()
        release.wait(timeout=5)
        return target

    async def scenario():
        queue = ApprovalQueue()
        prompt_open = asyncio.Event()
        release_prompt = asyncio.Event()
        graph, store = _graph(PermissionPolicy(allow=["custom:*"]), (
            (make_handoff_tools()[0], {"reason": "Need judgment"}, "prompt"),
            (deploy, {"target": "prod"}, "deploy"),
        ))

        async def render(_req):
            prompt_open.set()
            await release_prompt.wait()
            return InterruptResponse(action="Proceed")

        consumer = asyncio.create_task(consume(queue, render))
        cfg = _config(queue)
        running = asyncio.create_task(graph.ainvoke({"messages": [HumanMessage("go")]}, cfg))
        await prompt_open.wait()
        journal = CallJournal.open(store, cfg, [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        prompt_row = journal.entry(journal.key("prompt", "request_handoff"))
        assert prompt_row is None
        release_prompt.set()
        assert await asyncio.to_thread(started.wait, 5)
        journal = CallJournal.open(store, cfg, [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        deploy_row = journal.entry(journal.key("deploy", "deploy"))
        assert deploy_row is not None and deploy_row["state"] == "started"
        release.set()
        await running
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_cancelled_wait_is_not_a_failed_row():
    import pytest
    from ziro.handoff.tools import make_handoff_tools
    from langchain_core.messages import AIMessage
    from ziro.graph.journal import CallJournal

    async def scenario():
        queue = ApprovalQueue()
        opened = asyncio.Event()
        never = asyncio.Event()
        graph, store = _graph(PermissionPolicy(), ((make_handoff_tools()[0], {"reason": "Need judgment"}, "c1"),))

        async def render(_req):
            opened.set()
            await never.wait()
            return InterruptResponse(action="Proceed")

        consumer = asyncio.create_task(consume(queue, render))
        cfg = _config(queue)
        running = asyncio.create_task(graph.ainvoke({"messages": [HumanMessage("go")]}, cfg))
        await opened.wait()
        assert queue.cancel_scope("turn:t1") == 1
        from langgraph.errors import NodeCancelledError
        with pytest.raises(NodeCancelledError):
            await running
        journal = CallJournal.open(store, cfg, [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        entry = journal.entry(journal.key("c1", "request_handoff"))
        assert entry is None or entry["state"] != "failed"
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
    asyncio.run(scenario())


def test_an_automatic_allow_always_runs_its_call_but_grants_nothing(monkeypatch):
    """No consumer, so the default answers (source "policy"): the call runs, no grant is kept, the next call asks again."""
    from ziro.graph.interrupts import render_non_interactive
    from ziro.permissions.store import load_durable_grants

    monkeypatch.setenv("CHAT_ONCE_INTERRUPT_DEFAULT", "allow_always")
    ran: list[str] = []
    asked: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append(target)
        return target

    def default(req):
        asked.append(req.payload["tool"])
        return render_non_interactive(req)

    async def scenario():
        queue = ApprovalQueue(default=default)
        graph, store = _graph(PermissionPolicy(ask=["custom:*"]),
                              ((deploy, {"target": "a"}, "c1"), (deploy, {"target": "b"}, "c2")))
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, _config(queue))
        assert not out.get("__interrupt__")
        assert ran == ["a", "b"] and len(asked) == 2
        assert load_durable_grants(store, "u", "test") == set()
    asyncio.run(scenario())


def test_a_saved_automatic_answer_grants_nothing_on_replay():
    from ziro.graph.journal import CallJournal
    from ziro.permissions.store import load_durable_grants

    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append(target)
        return target

    async def scenario():
        graph, store = _graph(PermissionPolicy(ask=["custom:*"]), ((deploy, {"target": "prod"}, "c1"),))
        cfg = _config(ApprovalQueue())
        journal = CallJournal.open(store, cfg, [HumanMessage("go"), AIMessage("", id="ai-round")])
        assert journal is not None
        journal.asked(journal.gate_key("c1", "deploy"),
                      InterruptResponse(action="allow_always", source="policy").model_dump())
        await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
        assert ran == ["prod"] and load_durable_grants(store, "u", "test") == set()
    asyncio.run(scenario())
