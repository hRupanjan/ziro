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
    save_session_grant(store, thread_id, "custom:deploy", "human")
    assert load_session_grants(store, thread_id) == {"custom:deploy"}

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
    assert evaluate(PermissionPolicy(ask=["custom:*"]), "custom:deploy", "local", set(), set()).action == "ask"


def test_headless_default_never_writes_session_grant():
    from ziro.graph.approvals import ApprovalQueue, make_ask_human
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    queue = ApprovalQueue()
    child = make_ask_human(queue, scope="turn:root", depth=0, lineage=()).child("tester", "r1", 1)
    response = child.push(InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="approve")).result()
    assert response.source != "human"
    assert child.automatic_note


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

    rights = resolve_parent_rights({"tool_permissions": []}, {"configurable": {}},
                                   parent_core=["custom:deploy"], registry=ToolRegistry())
    assert rights == {"custom:deploy"}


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
    from langchain_core.tools import StructuredTool
    from ziro.graph.graph import mcp_hook_access
    from ziro.tools.registry import ToolRegistry

    registry = ToolRegistry()
    tool = StructuredTool.from_function(lambda: "ok", name="fetch", description="fetch")
    registry.register(tool, "server", source="mcp")
    _lookup, allowed = mcp_hook_access(registry, PermissionPolicy(ask=["server:*"]), None)
    assert not allowed("server:fetch")


def test_destructive_git_never_session_granted():
    from ziro.graph.nodes import _f06_verdict

    # The git overlay still asks for destructive calls even when their qualified
    # shell name is present in the session grants.
    verdict = _f06_verdict(PermissionPolicy(allow=["shell:run_shell"]), None,
                           {"configurable": {"workspace": "."}}, {"messages": []},
                           "shell:run_shell", "local", {"command": "git reset --hard"}, set(), set(),
                           frozenset({"shell:run_shell"}))
    assert verdict.git_kind == "destructive"
    assert verdict.decision.action == "ask"
