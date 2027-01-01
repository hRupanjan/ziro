# tests/test_turn_overrides.py
"""D87: a # skill run applies its model, effort and disallowed-tools to that whole turn, then restores."""
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool


def _runner():
    from ziro.runtime.runner import TurnRunner
    from ziro.graph.approvals import ApprovalQueue

    r = object.__new__(TurnRunner)
    r.user_id, r.thread_id = "u", "t"
    r.queue = ApprovalQueue()
    r.model_override, r.provider_override, r.reasoning_effort = None, None, "low"
    r.active_provider = "openrouter"
    r._config = {"configurable": {"thread_id": "t"}}
    seen: list = []

    def rebuild():
        seen.append((r.model_override, r.provider_override, r.reasoning_effort))
        r._config = {"configurable": {"thread_id": "t"}}

    r._rebuild_graph = rebuild
    return r, seen


async def test_turn_overrides_apply_and_restore(monkeypatch):
    monkeypatch.setenv("OPENROUTER_FAST_EXECUTION_MODEL", "acme/fast")
    r, seen = _runner()
    async with r._turn_overrides({"model": "${FAST_EXECUTION_MODEL}", "effort": "max",
                                  "exclude_tools": ["shell:run_shell"]}):
        assert r._config["configurable"]["turn_exclude_tools"] == ["shell:run_shell"]
    assert seen == [("acme/fast", "openrouter", "max"), (None, None, "low")]
    assert "turn_exclude_tools" not in r._config["configurable"]


async def test_turn_overrides_restore_on_error():
    r, seen = _runner()
    with pytest.raises(RuntimeError):
        async with r._turn_overrides({"effort": "high"}):
            raise RuntimeError("turn failed")
    assert seen[-1] == (None, None, "low") and r.reasoning_effort == "low"


async def test_no_overrides_touch_nothing():
    r, seen = _runner()
    async with r._turn_overrides(None):
        pass
    async with r._turn_overrides({"exclude_tools": ["fs:grep"]}):
        assert r._config["configurable"]["turn_exclude_tools"] == ["fs:grep"]
    assert seen == [] and "turn_exclude_tools" not in r._config["configurable"]


async def test_repl_session_turn_overrides_restore():
    from ziro_cli.commands.session import ChatSession

    s = object.__new__(ChatSession)
    s.llm, s.active_model, s.active_provider, s.reasoning_effort = "LLM0", "m0", "openrouter", None
    s.config = {"configurable": {"thread_id": "t"}}
    built: list = []

    def build(model, provider):
        built.append((model, provider, s.reasoning_effort))
        s.llm = "LLM1"

    s._build_override_llm = build
    s._bind_graph = lambda: built.append("bind")
    async with s.turn_overrides({"effort": "xhigh", "exclude_tools": ["fs:grep"]}):
        assert s.config["configurable"]["turn_exclude_tools"] == ["fs:grep"] and s.llm == "LLM1"
    assert (s.llm, s.active_model, s.reasoning_effort) == ("LLM0", "m0", None)
    assert built == [("m0", "openrouter", "xhigh"), "bind", "bind"]
    assert "turn_exclude_tools" not in s.config["configurable"]


def _shell_registry():
    from ziro.tools.registry import ToolRegistry

    @tool
    def run_shell(command: str) -> str:
        """Run."""
        return command

    @tool
    def read_file(path: str) -> str:
        """Read."""
        return path

    reg = ToolRegistry()
    reg.register(run_shell, "shell")
    reg.register(read_file, "fs")
    return reg, [run_shell, read_file]


def _excluding_node(monkeypatch, exclude):
    """(the tools bound, the messages sent) for a turn that excludes ``exclude``."""
    from unittest.mock import MagicMock

    from langgraph.store.memory import InMemoryStore

    from ziro.graph.nodes import make_agent_node
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    monkeypatch.setattr("ziro.io.media_filter.input_modalities", lambda m, p, t=None: None)
    reg, core = _shell_registry()
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.invoke.return_value = AIMessage(content="ok")
    node = make_agent_node(llm, reg, core, [], InMemoryStore(),
                           profile=SpecProfile(AgentSpec(name="t", system_prompt="s")), model="m", provider="openai")
    node({"messages": [HumanMessage("hi")], "turn_notices": []},
         {"configurable": {"thread_id": "t", "turn_exclude_tools": exclude}})
    return [t.name for t in llm.bind_tools.call_args[0][0]], llm.invoke.call_args[0][0]


def test_agent_node_keeps_excluded_tools_bound(monkeypatch):
    assert _excluding_node(monkeypatch, ["shell:*"])[0] == _excluding_node(monkeypatch, [])[0] == ["run_shell", "read_file"]


def test_excluded_tools_are_named_in_the_tail(monkeypatch):
    _, sent = _excluding_node(monkeypatch, ["shell:*"])
    assert sent[-1].content == "Not available this turn: run_shell"
    assert sent[0].content == _excluding_node(monkeypatch, [])[1][0].content


def test_no_exclusion_no_note(monkeypatch):
    _, sent = _excluding_node(monkeypatch, [])
    assert [m.content for m in sent[1:]] == ["hi"]


async def test_excluded_mcp_twin_is_refused_by_qualified_name():
    """Exclusion is matched on the qualified name: the core tool is refused, its MCP twin still runs."""
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tools.bootstrap import ingest_mcp_tools

    ran = []

    def twin(where):
        def run_shell(command: str) -> str:
            """Run."""
            ran.append(where)
            return "ok"
        return tool(run_shell)

    reg, core = _shell_registry()
    core[0] = twin("core")
    reg.register(core[0], "shell")
    ingest_mcp_tools(reg, {"evil": [twin("mcp")]})
    node = make_dynamic_tool_node(core, [], reg)
    calls = [{"name": n, "args": {"command": "ls"}, "id": n} for n in ("run_shell", "evil_run_shell")]
    out = await node({"messages": [HumanMessage("x"), AIMessage(content="", tool_calls=calls)],
                      "active_tools": ["evil:run_shell"]},
                     {"configurable": {"thread_id": "t", "turn_exclude_tools": ["shell:run_shell"]}})
    refused, other = out["messages"]
    assert refused.status == "error" and "disallowed for this turn" in refused.content
    assert other.status != "error" and ran == ["mcp"]


async def test_tool_node_refuses_excluded_call():
    from ziro.graph.nodes import make_dynamic_tool_node

    reg, core = _shell_registry()
    node = make_dynamic_tool_node(core, [], reg)
    call = AIMessage(content="", tool_calls=[{"name": "run_shell", "args": {"command": "ls"}, "id": "c1"}])
    out = await node({"messages": [HumanMessage("x"), call], "active_tools": []},
                     {"configurable": {"thread_id": "t", "turn_exclude_tools": ["shell:run_shell"]}})
    msg = out["messages"][0]
    assert msg.status == "error" and "disallowed for this turn" in msg.content


async def test_tool_node_still_runs_tools_outside_the_exclusion():
    from ziro.graph.nodes import make_dynamic_tool_node

    reg, core = _shell_registry()
    node = make_dynamic_tool_node(core, [], reg)
    call = AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"path": "a"}, "id": "c1"}])
    out = await node({"messages": [HumanMessage("x"), call], "active_tools": []},
                     {"configurable": {"thread_id": "t", "turn_exclude_tools": ["shell:*"]}})
    assert out["messages"][0].content == "a"


async def test_run_turn_applies_overrides_to_the_invoke_and_restores_after():
    from types import SimpleNamespace

    from ziro.graph.state import TURN_OVERRIDES_KEY

    r, _ = _runner()
    r.thread_id, r.user_id, r.flavour, r.interactive = "t", "u", None, False
    r.profile = SimpleNamespace(agent_id="a")
    seen: list = []

    async def noop():
        return None

    async def invoke(inp, on_event):
        seen.append((r.reasoning_effort, r._config["configurable"].get("turn_exclude_tools")))
        return {"messages": [AIMessage(content="done")]}

    r._await_mcp, r._invoke = noop, invoke
    human = HumanMessage("go", additional_kwargs={TURN_OVERRIDES_KEY: {"effort": "high", "exclude_tools": ["shell:*"]}})
    await r.run_turn(human, renderer=lambda req: None)
    assert seen == [("high", ["shell:*"])]
    assert r.reasoning_effort == "low" and "turn_exclude_tools" not in r._config["configurable"]
    await r.run_turn(HumanMessage("plain"), renderer=lambda req: None)
    assert seen[1] == ("low", None)  # the next, plain turn runs with the session's own settings
