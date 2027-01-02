"""Which tools a child gets: the ones its file declares, else its parent's, minus its disallowed ones.

The parent's permissions judge a declared tool the parent does not hold. Real ``run_subagent`` and real
child graphs; only the model is faked.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool
from langgraph.store.memory import InMemoryStore

from ziro.core.agent_profiles import subagent_profile
from ziro.permissions.models import PermissionPolicy
from ziro.sources import MappingSource, SubagentLibrary
from ziro.subagents.ceiling import SpawnCeiling
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, declared_not_held, reset_subagent_cache, run_subagent
from ziro.tools.registry import ToolRegistry

TOOLS = ("fs:read_file", "fs:grep", "fs_write:write_file", "shell:run_shell", "shell:read_shell", "shell:kill_shell", "web:fetch", "custom:lookup",
         "subagent:spawn_subagent")
META = {"search_tools", "load_tools", "unload_tools", "list_tools"}
ALLOW = PermissionPolicy(allow=["*"])


class _Model:
    """Records the tools bound to it and answers at once."""

    def __init__(self) -> None:
        self.bound: list[set[str]] = []

    def bind_tools(self, tools, *a, **k):
        self.bound.append({t.name for t in tools} - META)
        return self

    def with_retry(self, *a, **k):
        return self

    def invoke(self, *a, **k):
        return AIMessage(content="done")

    async def ainvoke(self, *a, **k):
        return AIMessage(content="done")


def _registry(names=TOOLS) -> ToolRegistry:
    reg = ToolRegistry()
    for qname in names:
        ns, name = qname.split(":")
        reg.register(StructuredTool.from_function(lambda x="": x, name=name, description=name), ns)
    return reg


@pytest.fixture(autouse=True)
def _hermetic(tmp_path, monkeypatch):
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    reset_subagent_cache()
    yield
    reset_subagent_cache()


async def _child(monkeypatch, frontmatter: str, *, parent, policy=ALLOW, denylist=(), registry=None, conf=None):
    """``(tools bound to the child, tools reported withheld)``."""
    model = _Model()
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: model)
    md = f"---\nname: kid\ndescription: helps\n{frontmatter}\n---\nYou help.\n"
    ctx = SpawnContext(
        llm=object(), store=InMemoryStore(), checkpointer=None, registry=registry or _registry(),
        parent_core=list(parent), skills=None, subagents=SubagentLibrary([MappingSource({"agents/kid.agent.md": md})]),
        ceiling=SpawnCeiling(policy, None, ("fs_write:*", "shell:*"), "default", tuple(denylist)))
    res = await run_subagent(
        "kid", "go", state={}, spawn_ctx=ctx, policy=SpawnPolicy(max_depth=3),
        config={"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "default", **(conf or {})}})
    assert res.status == "completed", res
    return model.bound[-1], res.withheld


async def test_declared_tools_are_exactly_what_the_child_gets(monkeypatch):
    got = await _child(monkeypatch, "tools: [fs:grep, web:fetch]", parent=["fs:read_file", "shell:run_shell"])
    assert got == ({"grep", "fetch"}, [])


async def test_a_declared_shell_brings_its_companions(monkeypatch):
    bound, _ = await _child(monkeypatch, "tools: [shell:run_shell]", parent=["fs:read_file"])
    assert bound == {"run_shell", "read_shell", "kill_shell"}


async def test_no_declared_tools_inherits_the_parents_and_no_more(monkeypatch):
    bound, _ = await _child(monkeypatch, "model: null", parent=["fs:read_file", "custom:lookup"])
    assert bound == {"read_file", "lookup"}


async def test_explicitly_empty_tools_means_none(monkeypatch):
    bound, _ = await _child(monkeypatch, "tools: []", parent=["fs:read_file"])
    assert bound == set()


@pytest.mark.parametrize("key", ["disallowed_tools", "disallowedTools"])
@pytest.mark.parametrize("value,left", [
    ("[fs:grep]", {"read_file", "run_shell"}), ("['fs:*']", {"run_shell"}), ("[fs]", {"run_shell"}),
    ("shell:run_shell, fs:grep", {"read_file"}),
])
async def test_disallowed_tools_leave_the_inherited_set(monkeypatch, key, value, left):
    bound, _ = await _child(monkeypatch, f"{key}: {value}", parent=["fs:*", "shell:run_shell"])
    assert bound == left


async def test_disallowed_tools_leave_a_declared_namespace(monkeypatch):
    bound, _ = await _child(monkeypatch, "tools: ['fs:*']\ndisallowed_tools: [fs:read_file]", parent=[])
    assert bound == {"grep"}


@pytest.mark.parametrize("token", ["fs:*", "fs"])
async def test_a_parents_wildcard_reaches_the_child(monkeypatch, token):
    bound, _ = await _child(monkeypatch, "model: null", parent=[token])
    assert bound == {"read_file", "grep"}


@pytest.mark.parametrize("policy", [
    PermissionPolicy(deny=["web:*", "shell:*"]), PermissionPolicy(ask=["web:*", "shell:*"], allow=["shell:*"])])
async def test_a_declared_tool_the_parent_is_gated_on_is_withheld_and_named(monkeypatch, policy):
    got = await _child(monkeypatch, "tools: [fs:read_file, web:fetch, shell:run_shell]", parent=[], policy=policy)
    assert got == ({"read_file"}, ["shell:run_shell", "web:fetch"])


async def test_the_parents_denylist_binds_a_declared_tool(monkeypatch):
    got = await _child(monkeypatch, "tools: [fs:read_file, web:fetch]", parent=[], denylist=["web:fetch"])
    assert got == ({"read_file"}, ["web:fetch"])


async def test_a_grandchild_inherits_from_its_own_parent_not_the_root(monkeypatch):
    bound, _ = await _child(monkeypatch, "model: null", parent=["fs:read_file", "shell:run_shell"],
                            conf={"subagent_depth": 1, "child_tools": ["fs:read_file"]})
    assert bound == {"read_file"}


async def test_the_child_config_carries_its_own_tools(monkeypatch):
    from ziro.subagents import orchestrator

    seen: dict = {}

    class Graph:
        async def ainvoke(self, state, config, **kw):
            seen.update(config["configurable"])
            return {"messages": [AIMessage(content="done")]}

    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: Graph())
    md = "---\ndescription: d\ndisallowed_tools: [shell]\n---\nhi"
    ctx = SpawnContext(
        llm=object(), store=InMemoryStore(), checkpointer=None, registry=_registry(),
        parent_core=["fs:*", "shell:run_shell"], skills=None,
        subagents=SubagentLibrary([MappingSource({"agents/kid.agent.md": md})]),
        ceiling=SpawnCeiling(ALLOW, None, (), "default"))
    await run_subagent("kid", "go", state={}, spawn_ctx=ctx, policy=SpawnPolicy(),
                       config={"configurable": {"thread_id": "t"}})
    assert seen["child_tools"] == ["fs:grep", "fs:read_file"]


def test_the_menu_names_inherited_and_disallowed_tools():
    from ziro.subagents.tool import _enumerate_children

    lib = SubagentLibrary([MappingSource({"agents/kid.agent.md": "---\ndescription: d\ndisallowed_tools: ['shell:*']\n---\nhi"})])
    assert _enumerate_children(SpawnPolicy(), lib) == "kid: d [tools: inherited from parent] [not: shell:*]"


def test_broken_frontmatter_does_not_inherit():
    """Broken YAML parses to empty frontmatter: the tool limits it meant to set are unknown."""
    assert subagent_profile("kid", {}).inherit_tools is False
    assert subagent_profile("kid", {"description": "d"}).inherit_tools is True


def test_untrusted_project_and_plugin_files_stay_within_the_parent():
    import dataclasses

    from ziro.core.agent_md import AgentDefinition

    fm: dict[str, object] = {"tools": ["web:fetch"]}
    own = subagent_profile("kid", fm, definition=AgentDefinition(fm, "", "kid"))
    reg = _registry()
    assert declared_not_held(reg, own, set()) == {"web:fetch"}
    assert declared_not_held(reg, dataclasses.replace(own, untrusted_project=True), set()) == set()
    assert declared_not_held(reg, dataclasses.replace(own, plugin_owner="p"), set()) == set()


def test_a_tool_switched_off_for_the_session_cannot_be_declared_back():
    """`coder` has no web tools in the shipped flavours because they are off, so never registered."""
    from ziro.core.agent_md import AgentDefinition

    fm: dict[str, object] = {"tools": ["web:fetch", "web:*"]}
    child = subagent_profile("kid", fm, definition=AgentDefinition(fm, "", "kid"))
    assert declared_not_held(_registry(["fs:read_file"]), child, set()) == set()


@pytest.mark.parametrize("flavour", ["development", "engineering", "research"])
def test_shipped_flavours_keep_web_tools_out_of_shell_agents_children(flavour, monkeypatch):
    from ziro.core import flavour_runtime
    from ziro.core.agent_profiles import get_agent_profile, get_subagent_profile
    from ziro.core.agent_profiles import get_flavour
    from ziro.tools.bootstrap import build_local_registry

    monkeypatch.setattr(flavour_runtime, "_ACTIVE", get_flavour(flavour))
    agent = get_agent_profile("analyst" if flavour == "research" else "coder")
    reg = build_local_registry(InMemoryStore(), profile=agent)
    for child in agent.load_subagent_policy().allowed_children:
        assert not [q for q in declared_not_held(reg, get_subagent_profile(child), set())
                    if q.startswith(("webfetch:", "websearch:"))], child
