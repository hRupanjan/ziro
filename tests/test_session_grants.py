from __future__ import annotations

from langgraph.store.memory import InMemoryStore

from ziro.permissions.models import PermissionPolicy
from ziro.permissions.policy import evaluate


def test_deny_rule_beats_session_grant():
    decision = evaluate(PermissionPolicy(deny=["fs_write:*"], ask=["fs_write:*"]),
                        "fs_write:write_file", "local", set(), set(),
                        session_grants=frozenset({"fs_write:write_file"}))
    assert decision.action == "deny"


def test_deny_rule_beats_durable_and_thread_grants():
    decision = evaluate(PermissionPolicy(deny=["custom:*"]), "custom:run", "local",
                        {"custom:run"}, {"custom:run"})
    assert decision.action == "deny"


def test_session_grants_are_a_separate_input():
    decision = evaluate(PermissionPolicy(ask=["custom:*"]), "custom:run", "local", set(), set(),
                        session_grants=frozenset({"custom:run"}))
    assert decision.action == "allow"


def test_nonhuman_fallback_allow_session_does_not_write_grant():
    import asyncio

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command
    from ziro.graph.graph import build_graph
    from ziro.graph.interrupts import InterruptRequest, InterruptResponse, resume_value
    from ziro.permissions.store import load_session_grants
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    @tool
    def deploy(target: str) -> str:
        """Deploy target."""
        return target

    class Model:
        def bind_tools(self, *_args, **_kwargs):
            return self

        def with_retry(self, *_args, **_kwargs):
            return self

        def invoke(self, messages, *_args, **_kwargs):
            if any(isinstance(message, ToolMessage) for message in messages):
                return AIMessage("done")
            return AIMessage("", tool_calls=[{"name": "deploy", "args": {"target": "prod"}, "id": "c1"}])

        async def ainvoke(self, messages, *_args, **_kwargs):
            return self.invoke(messages)

    store, saver = InMemoryStore(), InMemorySaver()
    graph = build_graph(
        Model(), store, saver,
        profile=SpecProfile(AgentSpec(name="test", tools=ToolConfig(core=(deploy,)),
                                      permissions=PermissionPolicy(ask=["custom:*"]))),
    )
    config = {"configurable": {"thread_id": "root", "session_id": "root", "user_id": "u",
                               "agent_id": "test"}}

    async def run():
        first = await graph.ainvoke({"messages": [HumanMessage("deploy")]}, config)
        intr = first["__interrupt__"][0]
        req = InterruptRequest.model_validate(intr.value)
        return await graph.ainvoke(Command(resume={
            intr.id: resume_value(req, InterruptResponse(action="allow_session", source="policy"))
        }), config)

    final = asyncio.run(run())
    assert not final.get("__interrupt__")
    assert load_session_grants(store, "root") == set()


def test_session_grant_store_lifecycle():
    from ziro.permissions.store import (
        clear_session_grants,
        load_session_grants,
        save_session_grant,
        session_of,
    )

    store = InMemoryStore()
    assert session_of({"session_id": "root", "thread_id": "child"}) == "root"
    save_session_grant(store, "root", "custom:run", "human")
    assert load_session_grants(store, "root") == {"custom:run"}
    clear_session_grants(store, "root")
    assert load_session_grants(store, "root") == set()


def test_session_grants_cleared_with_root_thread(tmp_path, monkeypatch):
    import asyncio

    from ziro.memory.checkpointer import delete_thread
    from ziro.permissions.store import load_session_grants, save_session_grant
    from ziro.state.threads_index import record_turn

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    thread_id = "u_default_f45grant"
    record_turn(thread_id, "u", "default", "root")

    class Checkpointer:
        async def adelete_thread(self, _thread_id):
            pass

    store = InMemoryStore()
    grants = {f"custom:deploy_{i}" for i in range(215)}
    for grant in grants:
        save_session_grant(store, thread_id, grant, "human")
    assert load_session_grants(store, thread_id) == grants

    assert asyncio.run(delete_thread(thread_id, checkpointer=Checkpointer(), store=store))
    assert load_session_grants(store, thread_id) == set()


def test_child_allow_session_lifts_root_and_sibling_ask():
    import asyncio

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver
    from ziro.graph.approvals import ApprovalQueue, consume, make_ask_human
    from ziro.graph.interrupts import InterruptResponse
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy a target."""
        ran.append(target)
        return target

    class Model:
        def bind_tools(self, *_args, **_kwargs):
            return self

        def with_retry(self, *_args, **_kwargs):
            return self

        def invoke(self, messages, *_args, **_kwargs):
            if any(isinstance(message, ToolMessage) for message in messages):
                return AIMessage("done")
            return AIMessage("", tool_calls=[{"name": "deploy", "args": {"target": "prod"}, "id": "c1"}])

        async def ainvoke(self, messages, *_args, **_kwargs):
            return self.invoke(messages)

    async def run() -> None:
        store, saver, queue = InMemoryStore(), InMemorySaver(), ApprovalQueue()
        spec = AgentSpec(name="test", tools=ToolConfig(core=(deploy,)),
                         permissions=PermissionPolicy(ask=["custom:*"]))
        graph = build_graph(Model(), store, saver, profile=SpecProfile(spec))
        consumer = asyncio.create_task(consume(
            queue, lambda _req: InterruptResponse(action="allow_session", source="human")))
        config = {"configurable": {"thread_id": "child-thread", "session_id": "root-thread",
                                   "user_id": "u", "agent_id": "child",
                                   "ask_human": make_ask_human(queue, scope="run:child-run", depth=1,
                                                               lineage=("child-run",))}}
        first = await graph.ainvoke({"messages": [HumanMessage("go")]}, config)
        assert not first.get("__interrupt__")
        consumer.cancel()
        await __import__("asyncio").gather(consumer, return_exceptions=True)
        root_config = {"configurable": {"thread_id": "root-thread", "session_id": "root-thread",
                                         "user_id": "u", "agent_id": "root",
                                         "ask_human": make_ask_human(queue, scope="turn:root-thread", depth=0,
                                                                     lineage=())}}
        second = await graph.ainvoke({"messages": [HumanMessage("go")]}, root_config)
        assert not second.get("__interrupt__")
        assert ran == ["prod", "prod"]

    asyncio.run(run())


def test_plain_allow_from_child_does_not_reach_root():
    import asyncio

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore
    from ziro.graph.approvals import ApprovalQueue, consume, make_ask_human
    from ziro.graph.graph import build_graph
    from ziro.graph.interrupts import InterruptResponse
    from ziro.permissions.store import load_session_grants
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    @tool
    def deploy(target: str) -> str:
        """Deploy target."""
        return target

    class Model:
        def bind_tools(self, *_args, **_kwargs): return self
        def with_retry(self, *_args, **_kwargs): return self
        def invoke(self, messages, *_args, **_kwargs):
            if any(isinstance(message, ToolMessage) for message in messages):
                return AIMessage("done")
            return AIMessage("", tool_calls=[{"name": "deploy", "args": {"target": "prod"}, "id": "c1"}])
        async def ainvoke(self, messages, *_args, **_kwargs): return self.invoke(messages)

    store, saver, queue = InMemoryStore(), InMemorySaver(), ApprovalQueue()
    graph = build_graph(Model(), store, saver, profile=SpecProfile(AgentSpec(
        name="test", tools=ToolConfig(core=(deploy,)), permissions=PermissionPolicy(ask=["custom:*"]),
    )))

    async def run():
        consumer = asyncio.create_task(consume(
            queue, lambda _req: InterruptResponse(action="allow", source="human")))
        config = {"configurable": {"thread_id": "child", "session_id": "root", "user_id": "u",
                                   "agent_id": "child", "ask_human": make_ask_human(
                                       queue, scope="turn:child", depth=0, lineage=())}}
        await graph.ainvoke({"messages": [HumanMessage("deploy")]}, config)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        root_asked = asyncio.Event()
        async def approve_root(_req):
            root_asked.set()
            return InterruptResponse(action="allow", source="human")
        root_consumer = asyncio.create_task(consume(queue, approve_root))
        root_config = {"configurable": {"thread_id": "root", "session_id": "root", "user_id": "u",
                                        "agent_id": "root", "ask_human": make_ask_human(
                                            queue, scope="turn:root", depth=0, lineage=())}}
        try:
            root = await graph.ainvoke({"messages": [HumanMessage("deploy")]}, root_config)
            return root, root_asked.is_set()
        finally:
            root_consumer.cancel()
            await asyncio.gather(root_consumer, return_exceptions=True)

    root, asked = asyncio.run(run())
    assert not root.get("__interrupt__")
    assert asked
    assert load_session_grants(store, "root") == set()


def test_headless_default_never_writes_session_grant():
    import asyncio

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver
    from ziro.graph.approvals import ApprovalQueue, make_ask_human
    from ziro.graph.graph import build_graph
    from ziro.permissions.store import load_session_grants
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy target."""
        ran.append(target)
        return target

    class Model:
        def bind_tools(self, *_args, **_kwargs): return self
        def with_retry(self, *_args, **_kwargs): return self
        def invoke(self, messages, *_args, **_kwargs):
            if any(isinstance(message, ToolMessage) for message in messages):
                return AIMessage("done")
            return AIMessage("", tool_calls=[{"name": "deploy", "args": {"target": "prod"}, "id": "c1"}])
        async def ainvoke(self, messages, *_args, **_kwargs): return self.invoke(messages)

    store, queue = InMemoryStore(), ApprovalQueue()
    graph = build_graph(Model(), store, InMemorySaver(), profile=SpecProfile(AgentSpec(
        name="test", tools=ToolConfig(core=(deploy,)), permissions=PermissionPolicy(ask=["custom:*"]),
    )))
    config = {"configurable": {"thread_id": "root", "session_id": "root", "user_id": "u",
                               "agent_id": "test", "ask_human": make_ask_human(
                                   queue, scope="turn:root", depth=0, lineage=())}}

    result = asyncio.run(graph.ainvoke({"messages": [HumanMessage("deploy")]}, config))
    assert not result.get("__interrupt__")
    assert ran == []
    assert load_session_grants(store, "root") == set()


def test_ceiling_deny_beats_session_grant():
    from ziro.subagents.ceiling import SpawnCeiling, ceiling_withheld

    ceiling = SpawnCeiling(PermissionPolicy(deny=["shell:*"], allow=["shell:run_shell"]), None,
                           ("shell:*",), "root")
    withheld = ceiling_withheld(ceiling, {"shell:run_shell"}, config={"configurable": {}},
                                source_of=lambda _q: "local", thread_grants=set(), durable_grants=set(),
                                session_grants=frozenset({"shell:run_shell"}))
    assert withheld == {"shell:run_shell"}


def test_ceiling_reads_session_grant():
    from ziro.subagents.ceiling import SpawnCeiling, ceiling_withheld

    ceiling = SpawnCeiling(PermissionPolicy(ask=["shell:*"], allow=["shell:run_shell"]), None,
                           ("shell:*",), "root")
    withheld = ceiling_withheld(ceiling, {"shell:run_shell"}, config={"configurable": {}},
                                source_of=lambda _q: "local", thread_grants=set(), durable_grants=set(),
                                session_grants=frozenset({"shell:run_shell"}))
    assert not withheld


def test_session_grant_not_in_parent_rights():
    from ziro.subagents.orchestrator import resolve_parent_rights
    from ziro.tools.registry import ToolRegistry

    rights = resolve_parent_rights(
        {"tool_permissions": []}, {"configurable": {"session_grants": ["custom:deploy"]}},
        parent_core=["custom:read"], registry=ToolRegistry())
    assert rights == {"custom:read"}


def test_child_allow_always_stays_with_child():
    store = InMemoryStore()
    from ziro.permissions.store import load_durable_grants, save_durable_grant

    save_durable_grant(store, "u", "child", "custom:deploy")
    assert load_durable_grants(store, "u", "root") == set()
    assert load_durable_grants(store, "u", "child") == {"custom:deploy"}


def test_lsp_sees_session_grants():
    from ziro.modes.models import ModeSpec
    from ziro.permissions.mode import apply_mode

    verdict = apply_mode(PermissionPolicy(ask=["fs:read_file"]),
                         ModeSpec(name="normal", preset="passthrough"), "lsp:hover", "local",
                         set(), set(), ("fs_write:*", "shell:*"), frozenset({"fs:read_file"}))
    assert verdict.action == "allow"


def test_mcp_hook_access_ignores_session_grants():
    from langgraph.store.memory import InMemoryStore
    from langchain_core.tools import StructuredTool
    from ziro.graph.graph import mcp_hook_access
    from ziro.permissions.store import load_session_grants, save_session_grant
    from ziro.tools.registry import ToolRegistry

    registry = ToolRegistry()
    tool = StructuredTool.from_function(lambda: "ok", name="fetch", description="fetch")
    registry.register(tool, "server", source="mcp")
    store = InMemoryStore()
    save_session_grant(store, "root", "server:fetch", "human")
    _lookup, allowed = mcp_hook_access(registry, PermissionPolicy(ask=["server:*"]), None)
    assert load_session_grants(store, "root") == {"server:fetch"}
    assert not allowed("server:fetch")


def test_destructive_git_never_session_granted():
    import asyncio

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver
    from ziro.graph.approvals import ApprovalQueue, consume, make_ask_human
    from ziro.graph.graph import build_graph
    from ziro.graph.interrupts import InterruptResponse
    from ziro.permissions.store import load_session_grants
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig
    from ziro.tools.registry import ToolRegistry

    ran: list[str] = []

    @tool
    def run_shell(command: str) -> str:
        """Run a command."""
        ran.append(command)
        return "done"

    class Model:
        def bind_tools(self, *_args, **_kwargs): return self
        def with_retry(self, *_args, **_kwargs): return self
        def invoke(self, messages, *_args, **_kwargs):
            if any(isinstance(message, ToolMessage) for message in messages):
                return AIMessage("done")
            return AIMessage("", tool_calls=[{
                "name": "run_shell", "args": {"command": "git reset --hard"}, "id": "git-call",
            }])
        async def ainvoke(self, messages, *_args, **_kwargs): return self.invoke(messages)

    store, queue, registry = InMemoryStore(), ApprovalQueue(), ToolRegistry()
    registry.register(run_shell, "shell")
    graph = build_graph(
        Model(), store, InMemorySaver(), registry=registry,
        profile=SpecProfile(AgentSpec(
            name="test", tools=ToolConfig(core=("shell:run_shell",)),
            permissions=PermissionPolicy(allow=["shell:run_shell"]),
        )),
    )
    config = {"configurable": {"thread_id": "root", "session_id": "root", "user_id": "u",
                               "agent_id": "test", "workspace": ".",
                               "ask_human": make_ask_human(queue, scope="turn:root", depth=0, lineage=())}}

    async def run():
        consumer = asyncio.create_task(consume(
            queue, lambda _req: InterruptResponse(action="allow_session", source="human")))
        try:
            return await graph.ainvoke({"messages": [HumanMessage("reset")]}, config)
        finally:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)

    result = asyncio.run(run())
    assert not result.get("__interrupt__")
    assert ran == ["git reset --hard"]
    assert load_session_grants(store, "root") == set()
