"""A child graph binds only tools inside its allowed view (F09 + spawn ceiling).

``ToolRegistry.view`` narrows what a child may discover, but ``build_graph`` binds the
child's declared core tools through ``registry.get``. These tests build a REAL child
graph (no mocked ``get_child_graph``) and read the tools actually bound to the child
LLM, so a view that hands out a tool outside its allowed set fails here.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.store.memory import InMemoryStore

from ziro.permissions.models import PermissionPolicy
from ziro.subagents.ceiling import SpawnCeiling
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, reset_subagent_cache, run_subagent
from ziro.tools.registry import ToolRegistry

HITL = PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*", "fs_write:*"])
CFG: RunnableConfig = {"configurable": {"thread_id": "t", "user_id": "u1", "agent_id": "default"}}
CHILD_MD = (
    "---\n"
    "name: shelly\n"
    "description: runs commands\n"
    "tools:\n"
    "  - shell:run_shell\n"
    "  - fs_write:write_file\n"
    "  - fs:read_file\n"
    "---\n"
    "You run commands.\n"
)


class _BindRecorder:
    """Fake chat model: records every ``bind_tools`` argument and answers once."""

    def __init__(self) -> None:
        self.bound: list[list[str]] = []

    def bind_tools(self, tools, *a, **k):
        self.bound.append([t.name for t in tools])
        return self

    def with_retry(self, *a, **k):
        return self

    def invoke(self, *a, **k):
        return AIMessage(content="done")

    async def ainvoke(self, *a, **k):
        return AIMessage(content="done")


def _registry() -> ToolRegistry:
    reg = ToolRegistry()

    @tool
    def run_shell(command: str) -> str:
        """Run a command."""
        return command

    @tool
    def write_file(path: str, text: str) -> str:
        """Write a file."""
        return path

    @tool
    def read_file(path: str) -> str:
        """Read a file."""
        return path

    reg.register(run_shell, "shell")
    reg.register(write_file, "fs_write")
    reg.register(read_file, "fs")
    return reg


def _lib():
    from ziro.sources import MappingSource, SubagentLibrary

    return SubagentLibrary([MappingSource({"agents/shelly.agent.md": CHILD_MD})])


@pytest.fixture(autouse=True)
def _hermetic(tmp_path, monkeypatch):
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    reset_subagent_cache()
    yield
    reset_subagent_cache()


def _spawn(monkeypatch, *, parent_core, ceiling):
    llm = _BindRecorder()
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: llm)
    ctx = SpawnContext(
        llm=object(),
        store=InMemoryStore(),
        checkpointer=None,
        registry=_registry(),
        parent_core=list(parent_core),
        subagents=_lib(),
        skills=None,
        ceiling=ceiling,
    )
    return llm, ctx


async def _bound_tools(monkeypatch, *, parent_core, ceiling) -> tuple[set[str], list[str]]:
    llm, ctx = _spawn(monkeypatch, parent_core=parent_core, ceiling=ceiling)
    res = await run_subagent(
        "shelly", "go", state={}, config=CFG, spawn_ctx=ctx, policy=SpawnPolicy()
    )
    assert res.status == "completed", res
    assert llm.bound, "the child LLM was never bound to tools"
    return {n for names in llm.bound for n in names}, res.withheld


async def test_hitl_parent_child_graph_binds_no_withheld_tools(monkeypatch):
    ceiling = SpawnCeiling(
        policy=HITL,
        modes_config=None,
        mutating_globs=("fs_write:*", "shell:*"),
        agent_id="default",
    )
    bound, withheld = await _bound_tools(
        monkeypatch,
        parent_core=["shell:run_shell", "fs_write:write_file", "fs:read_file"],
        ceiling=ceiling,
    )
    assert withheld == ["fs_write:write_file", "shell:run_shell"]
    assert "read_file" in bound
    assert not {"run_shell", "write_file"} & bound


async def test_child_gets_a_declared_tool_the_parent_lacks_but_is_allowed(monkeypatch):
    """The parent never held either: its policy allows writes and default-denies shell."""
    allow_all = SpawnCeiling(
        policy=PermissionPolicy(default_action="allow"),
        modes_config=None,
        mutating_globs=(),
        agent_id="default",
    )
    bound, withheld = await _bound_tools(
        monkeypatch, parent_core=["fs:read_file"], ceiling=allow_all
    )
    assert {"read_file", "write_file"} <= bound
    assert "run_shell" not in bound and withheld == ["shell:run_shell"]


def test_view_hands_out_only_allowed_tools():
    view = _registry().view({"fs:read_file"})
    every = ["shell:run_shell", "fs_write:write_file", "fs:read_file"]
    assert [t.name for t in view.get(every)] == ["read_file"]
    assert [t.name for t in view.select(["run_shell", "shell:run_shell", "read_file"])] == [
        "read_file"
    ]


def test_full_registry_still_hands_out_everything():
    reg = _registry()
    every = ["shell:run_shell", "fs_write:write_file", "fs:read_file"]
    assert [t.name for t in reg.get(every)] == ["run_shell", "write_file", "read_file"]
    assert [t.name for t in reg.select(["run_shell", "fs:read_file"])] == [
        "run_shell",
        "read_file",
    ]
