"""F45 phase 5: compiled children (SDK only).

``AgentSpec.compiled`` registers a prebuilt LangGraph graph that ``run_subagent`` runs
in place of a ziro-compiled child. Depth, caps, the allowlist and the spawn ceiling
still apply; the graph gets the ceiling-filtered registry view in
``configurable["registry"]`` and the labelled ``ask_human``. A HITL-gated parent
refuses a compiled child that declares a shell or write tool the ceiling withholds,
and a raw ``interrupt()`` takes the 5.1 fallback.
"""

from __future__ import annotations

import asyncio

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command, Interrupt

from ziro.graph.approvals import ApprovalQueue, consume, make_ask_human
from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
from ziro.permissions.models import PermissionPolicy
from ziro.sources import SubagentLibrary
from ziro.spec import AgentSpec, ToolConfig
from ziro.subagents.ceiling import SpawnCeiling
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, run_subagent
from ziro.tools.registry import ToolRegistry

HITL = PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*", "fs_write:*"])
CFG = {"configurable": {"thread_id": "root", "user_id": "u1", "agent_id": "default"}}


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


REG = _registry()


def _ctx(lib: SubagentLibrary, *, parent_core: tuple[str, ...] = ("fs:read_file", "shell:run_shell")):
    return SpawnContext(
        llm=object(), store=InMemoryStore(), checkpointer=None, registry=REG,
        parent_core=list(parent_core), subagents=lib, skills=None,
        ceiling=SpawnCeiling(
            policy=HITL, modes_config=None, mutating_globs=("fs_write:*", "shell:*"), agent_id="default",
        ),
    )


def _lib(spec: AgentSpec) -> SubagentLibrary:
    return SubagentLibrary([], specs=[spec])


async def test_compiled_child_result_folds_back():
    class CompiledGraph:
        checkpointer = None

        async def ainvoke(self, _state, _config, **_kwargs):
            return {"messages": [HumanMessage("task"), AIMessage("compiled answer")]}

    lib = _lib(AgentSpec(name="helper", compiled=CompiledGraph()))
    result = await run_subagent(
        "helper", "go", state={"subagent_runs": []}, config=CFG,
        spawn_ctx=_ctx(lib), policy=SpawnPolicy(),
    )
    assert result.status == "completed"
    assert result.summary == "compiled answer"


async def test_compiled_child_gets_filtered_registry():
    seen: dict = {}

    class CompiledGraph:
        checkpointer = None

        async def ainvoke(self, _state, config, **_kwargs):
            seen["registry"] = config["configurable"]["registry"]
            return {"messages": [HumanMessage("task"), AIMessage("done")]}

    lib = _lib(AgentSpec(name="helper", tools=ToolConfig(core=("fs:read_file",)), compiled=CompiledGraph()))
    result = await run_subagent(
        "helper", "go", state={"subagent_runs": []}, config=CFG,
        spawn_ctx=_ctx(lib), policy=SpawnPolicy(),
    )
    assert result.status == "completed"
    exposed = {d.qualified_name for d in seen["registry"].all_descriptors()}
    assert "fs:read_file" in exposed
    assert "shell:run_shell" not in exposed


async def test_hitl_parent_refuses_shell_compiled_child():
    class CompiledGraph:
        checkpointer = None

        async def ainvoke(self, _state, _config, **_kwargs):
            raise AssertionError("a refused compiled child must not run")

    lib = _lib(AgentSpec(
        name="helper", tools=ToolConfig(core=("shell:run_shell", "fs:read_file")), compiled=CompiledGraph(),
    ))
    result = await run_subagent(
        "helper", "go", state={"subagent_runs": []}, config=CFG,
        spawn_ctx=_ctx(lib), policy=SpawnPolicy(),
    )
    assert result.status == "denied"
    assert result.withheld == ["shell:run_shell"]


async def test_compiled_child_raw_interrupt_reaches_queue():
    req = InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="needs approval")
    seen: list[InterruptRequest] = []
    resumed: list[dict] = []

    class CompiledGraph:
        checkpointer = InMemorySaver()

        async def ainvoke(self, value, _config, **_kwargs):
            if isinstance(value, Command):
                resumed.append(value.resume["raw-call"])
                return {"messages": [HumanMessage("task"), AIMessage("done")]}
            return {"__interrupt__": [Interrupt(value=req.model_dump(), id="raw-call")]}

    lib = _lib(AgentSpec(name="helper", compiled=CompiledGraph()))
    queue = ApprovalQueue()

    def render(request: InterruptRequest) -> InterruptResponse:
        seen.append(request)
        return InterruptResponse(action="allow", source="human")

    consumer = asyncio.create_task(consume(queue, render))
    while queue.consumers == 0:
        await asyncio.sleep(0)
    try:
        result = await run_subagent(
            "helper", "task", state={"subagent_runs": []},
            config={"configurable": {**CFG["configurable"],
                                     "ask_human": make_ask_human(queue, scope="turn:root", depth=0, lineage=())}},
            spawn_ctx=_ctx(lib), policy=SpawnPolicy(),
        )
    finally:
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    assert result.status == "completed"
    assert seen[0].reason.startswith("[helper, depth 1]")
    assert resumed[0]["action"] == "allow"


async def test_compiled_child_recovery_fails_closed(tmp_path, monkeypatch):
    """A compiled child cannot be rebuilt from its spawn record: recovery marks the
    record error instead of recompiling it as a normal profile."""
    import ziro.subagents.orchestrator as orch

    from ziro.core.paths import resolve_workspace_data_dir
    from ziro.subagents.records import SqliteSpawnRecords

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()

    class Saver:
        def __init__(self, path) -> None:
            self.spawn_records = SqliteSpawnRecords(path)
            self.deleted: list[str] = []

        async def adelete_thread(self, thread_id: str) -> None:
            self.deleted.append(thread_id)

    lib = _lib(AgentSpec(name="helper", compiled=object()))
    saver = Saver(tmp_path / "checkpoints.db")
    ctx = SpawnContext(
        llm=object(), store=InMemoryStore(), checkpointer=saver, registry=REG,
        parent_core=["fs:read_file"], subagents=lib, skills=None,
        ceiling=SpawnCeiling(
            policy=HITL, modes_config=None, mutating_globs=("fs_write:*", "shell:*"), agent_id="default",
        ),
    )
    run_id = "root::sub::helper::1-abc"
    await saver.spawn_records.put({
        "run_id": run_id, "data_dir": str(resolve_workspace_data_dir()), "user_id": "u1",
        "session_id": "root", "root_thread": "root", "parent_thread": "root", "parent_ai_message_id": "ai1",
        "parent_position": 0, "task_index": 0, "parent_agent_id": "default", "agent_id": "helper", "task": "go",
        "depth": 1, "attempt": 0, "model": "", "provider": "", "route": None, "effort": None,
        "response_format": None,
        "configurable": {"thread_id": run_id, "user_id": "u1", "plugins_headless": True,
                         "memory_write_kinds": ["agent"], "subagent_depth": 1, "compiled_child": True},
        "ceiling_rights": ["fs:read_file"], "background": False, "continuation_step": 0,
        "result": None, "status": "running", "owner": "{}", "lease_until": 0.0,
    })

    driven = await orch.recover("root", spawn_ctx=ctx, policy=SpawnPolicy(), config=CFG)
    assert driven == [run_id]
    result = await asyncio.wait_for(orch._RUN_FUTURES[run_id], 10)
    assert result.status == "error"
    assert "compiled graph" in result.summary
    saved = await saver.spawn_records.get(run_id)
    assert saved is not None and saved["status"] == "error"
