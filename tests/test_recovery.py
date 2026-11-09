"""F45 phase 2: a restart finds the children a dead process left, and offers to continue or leave them.

The crash tests start a real process (``recovery_crash_driver``) that dies with ``os._exit(1)``, then reopen
the same sqlite DBs and thread here and call ``resume_pending``, as ``test_resume_pending`` does for a turn.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.store.memory import InMemoryStore

import ziro.subagents.orchestrator as orch
from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
from ziro.state import threads_index
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext
from ziro.subagents.records import SqliteSpawnRecords
from ziro.tools.registry import ToolRegistry
from tests import recovery_crash_driver as driver
from tests.test_plugin_agent_spawn import _Graph, _reg, plugin_env  # noqa: F401  (plugin_env is a fixture)

_REPO = Path(__file__).resolve().parents[1]


DATABASE_URL = os.getenv("DATABASE_URL")


def _wipe_postgres() -> None:
    """The Postgres tables outlive a test (the sqlite DB lives in the test's own workspace): drop the driver's thread."""
    import psycopg

    with psycopg.connect(str(DATABASE_URL)) as db:
        db.execute("DELETE FROM spawn_record WHERE root_thread=%s", (driver.THREAD,))
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            db.execute(f"DELETE FROM {table} WHERE thread_id=%s OR starts_with(thread_id, %s)",
                       (driver.THREAD, f"{driver.THREAD}::sub::"))


@pytest.fixture(autouse=True)
def _workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    orch.reset_subagent_cache()
    orch._RUN_FUTURES.clear()
    if DATABASE_URL:
        _wipe_postgres()
    yield
    if DATABASE_URL:
        _wipe_postgres()


def _env(tmp_path, case: str) -> dict[str, str]:
    crash_dir = tmp_path / "crash"
    crash_dir.mkdir(exist_ok=True)
    return {**os.environ, "PYTHONPATH": str(_REPO), driver.CRASH_DIR: str(crash_dir)}


def _crash(case: str, tmp_path, monkeypatch) -> Path:
    """Run the driver's real turn in a subprocess that ``os._exit(1)``s at the case's named point."""
    env = _env(tmp_path, case)
    monkeypatch.setenv(driver.CRASH_DIR, env[driver.CRASH_DIR])
    done = subprocess.run([sys.executable, str(_REPO / "tests" / "recovery_crash_driver.py"), case],
                          cwd=_REPO, env=env, check=False, timeout=600)
    assert done.returncode == 1  # died at the named point: not finished, not crashed some other way
    return Path(env[driver.CRASH_DIR])


def _lines(path: Path) -> list[str]:
    return path.read_text().splitlines() if path.exists() else []


def _db() -> Path:
    from ziro.core.paths import resolve_workspace_data_dir

    return resolve_workspace_data_dir() / "checkpoints.db"


def _select(query: str) -> list[tuple]:
    """Rows straight from the spawn_record table of whichever backend the run used."""
    if DATABASE_URL:
        import psycopg

        with psycopg.connect(DATABASE_URL) as db:
            return db.execute(query.replace("?", "%s"), (driver.THREAD,)).fetchall()
    con = sqlite3.connect(_db())
    try:
        return con.execute(query, (driver.THREAD,)).fetchall()
    finally:
        con.close()


def _child_rows() -> list[tuple[str, str]]:
    """``(status, result)`` of every child record of the driver's thread."""
    return _select("SELECT status, result FROM spawn_record WHERE root_thread=? AND run_id <> root_thread")


def _child_background() -> list[bool]:
    return [bool(row[0]) for row in _select(
        "SELECT background FROM spawn_record WHERE root_thread=? AND run_id <> root_thread")]


async def _attached(runner, render):
    """A consumer for the whole session, as the TUI has: a recovered child's prompt needs one after the turn."""
    from ziro.graph.approvals import consume

    consumer = asyncio.create_task(consume(runner.queue, render))
    while runner.queue.consumers == 0:
        await asyncio.sleep(0)
    return consumer


def _relaunch(case: str, answer_to_offer: str, monkeypatch, *, then: str | None = None, wait_background: bool = False):
    """Reopen the same DBs and thread here, answer the offer; returns what the test asserts on."""
    async def scenario():
        import ziro.subagents.recovery as recovery

        driver.install(monkeypatch.setattr, lambda k, v: os.environ.get(k) or monkeypatch.setenv(k, v))
        driven: list[list[str]] = []
        real_recover = recovery.recover

        async def spy(*args, **kwargs):
            driven.append(await real_recover(*args, **kwargs))
            return driven[-1]

        monkeypatch.setattr(recovery, "recover", spy)
        runner = driver.runner_for(case)
        offers: list[InterruptRequest] = []
        prompts: list[InterruptRequest] = []

        def render(req: InterruptRequest) -> InterruptResponse:
            if req.kind is InterruptKind.RESUME_TURN:
                offers.append(req)
                return InterruptResponse(action=answer_to_offer, source="human")
            prompts.append(req)
            return InterruptResponse(action="allow", source="human")

        announced: list[tuple[str, str, str]] = []
        runner._subagent_done_sink = lambda rid, aid, st: announced.append((rid, aid, st))
        async with runner.session():
            consumer = await _attached(runner, render)
            result = await runner.resume_pending(render)
            background = None
            if wait_background:
                bg = orch.get_background_subagent(driver.THREAD, "sub_1")
                assert bg is not None
                await asyncio.wait_for(bg.wait(), 60)
                background = bg.result
            followup = None
            if then is not None:
                followup = await runner.run_turn(HumanMessage(then), renderer=render)
            assert runner.graph is not None
            messages = list((await runner.graph.aget_state(runner._config)).values["messages"])
            consumer.cancel()
        return SimpleNamespace(result=result, left=runner.left_cut_off, offers=offers, prompts=prompts,
                               messages=messages, background=background, followup=followup, driven=driven, announced=announced)

    return asyncio.run(scenario())


def _spawn_results(messages) -> list[str]:
    return [str(m.content) for m in messages if isinstance(m, ToolMessage) and m.tool_call_id == "spawn-1"]


def test_restart_with_child_prompt_open(tmp_path, monkeypatch):
    crash_dir = _crash("prompt", tmp_path, monkeypatch)
    assert len(_lines(crash_dir / "prompts.jsonl")) == 1 and not (crash_dir / "runs.log").exists()
    assert [status for status, _ in _child_rows()] == ["running"]
    out = _relaunch("prompt", "continue", monkeypatch)
    assert [o.reason for o in out.offers] == ["The last turn on this thread was cut off. Continue it?"]
    assert [p.kind for p in out.prompts] == [InterruptKind.TOOL_PERMISSION]  # the child's prompt, asked again
    assert out.prompts[0].reason.startswith("[worker, depth 1]")
    assert _lines(crash_dir / "runs.log") == ["started:one"]  # the child ran its call once, after the answer
    assert len(out.driven) == 1 and len(out.driven[0]) == 1  # recovery drove the child before the root step resumed
    assert out.result is not None and str(out.messages[-1].content) == "completed"
    results = _spawn_results(out.messages)
    assert len(results) == 1 and "child done" in results[0]  # the parent's spawn call returned once
    assert [status for status, _ in _child_rows()] == ["done"]


def test_restart_leave_abandons_children(tmp_path, monkeypatch):
    crash_dir = _crash("prompt", tmp_path, monkeypatch)
    out = _relaunch("prompt", "leave", monkeypatch, then="and now?")
    assert out.result is None and out.left
    assert out.driven == [] and out.prompts == []  # no child was driven, so nothing was asked
    assert not (crash_dir / "runs.log").exists()
    assert [status for status, _ in _child_rows()] == ["error"]
    assert out.followup is not None and out.followup.reply == "completed"  # the next message runs normally
    assert len(_spawn_results(out.messages)) == 1 and "child done" not in _spawn_results(out.messages)[0]
    assert threads_index.turn_marker(driver.THREAD) is None


def test_background_child_cut_off_between_turns_is_offered(tmp_path, monkeypatch):
    crash_dir = _crash("bgprompt", tmp_path, monkeypatch)
    assert threads_index.turn_marker(driver.THREAD) is None  # the turn ended normally; only the child was cut off
    assert [status for status, _ in _child_rows()] == ["running"]
    out = _relaunch("bgprompt", "continue", monkeypatch, wait_background=True)
    assert [o.reason for o in out.offers] == ["Subagents were still running when ziro stopped. Continue them?"]
    assert out.result is None  # no turn to resume: only the child is driven
    assert [p.kind for p in out.prompts] == [InterruptKind.TOOL_PERMISSION]
    assert out.background is not None and out.background.status == "completed" and "child done" in out.background.summary
    assert _lines(crash_dir / "runs.log") == ["started:one"]
    assert [status for status, _ in _child_rows()] == ["done"]


def test_foreground_child_escalated_to_background_is_recovered_as_background(tmp_path, monkeypatch):
    crash_dir = _crash("escalate", tmp_path, monkeypatch)
    assert _lines(crash_dir / "runs.log") == ["started:slow"]
    assert threads_index.turn_marker(driver.THREAD) is None  # the turn ended with the child's handle
    assert _child_background() == [True]  # the escalation was saved
    out = _relaunch("escalate", "continue", monkeypatch, wait_background=True)
    assert out.background is not None and out.background.status == "completed"
    assert [(a[1], a[2]) for a in out.announced] == [("worker", "completed")]  # the user hears about it, as before


def test_restart_while_child_runs_mid_step(tmp_path, monkeypatch):
    crash_dir = _crash("tool", tmp_path, monkeypatch)
    assert _lines(crash_dir / "runs.log") == ["started:first", "started:second"]  # died inside the second call
    out = _relaunch("tool", "continue", monkeypatch)
    assert len(out.driven) == 1 and len(out.driven[0]) == 1
    assert out.prompts == []  # both gates were answered before the crash
    assert _lines(crash_dir / "runs.log") == ["started:first", "started:second"]  # nothing ran twice
    assert out.result is not None and str(out.messages[-1].content) == "completed"
    results = _spawn_results(out.messages)
    assert len(results) == 1 and "child done" in results[0]


def test_second_process_never_drives_first_process_children(tmp_path, monkeypatch):
    env = _env(tmp_path, "hold")
    crash_dir = Path(env[driver.CRASH_DIR])
    monkeypatch.setenv(driver.CRASH_DIR, str(crash_dir))
    first = subprocess.Popen([sys.executable, str(_REPO / "tests" / "recovery_crash_driver.py"), "hold"],
                             cwd=_REPO, env=env)
    try:
        deadline = time.monotonic() + 600
        while not _lines(crash_dir / "prompts.jsonl"):  # the first process is alive, its child waiting on a prompt
            assert first.poll() is None and time.monotonic() < deadline
            time.sleep(0.1)
        before = _child_rows()
        out = _relaunch("hold", "continue", monkeypatch)
        assert out.offers == [] and out.prompts == [] and out.result is None  # nothing of the first's is offered
        assert _child_rows() == before == [("running", None)]
        assert not (crash_dir / "runs.log").exists()  # the second process drove nothing
    finally:
        (crash_dir / "release").write_text("go")
        assert first.wait(timeout=600) == 0
    assert _lines(crash_dir / "runs.log") == ["started:one"]  # the first drove its own child to the end


# ---- unit tests: a child record the real run wrote, or a hand-made one --------------------------------------

class _Saver:
    """A checkpointer double with real spawn records."""

    def __init__(self, path: Path) -> None:
        self.spawn_records = SqliteSpawnRecords(path)
        self.deleted: list[str] = []

    async def adelete_thread(self, thread_id: str) -> None:
        self.deleted.append(thread_id)


def _record(**updates) -> dict:
    from ziro.core.paths import resolve_workspace_data_dir

    return {
        "run_id": "root::sub::tester::1-abc", "data_dir": str(resolve_workspace_data_dir()), "user_id": "u",
        "session_id": "root", "root_thread": "root", "parent_thread": "root", "parent_ai_message_id": "ai1",
        "parent_position": 0, "task_index": 0, "parent_agent_id": "default", "agent_id": "tester", "task": "go",
        "depth": 1, "attempt": 0, "model": "m", "provider": "openrouter", "route": None, "effort": None,
        "response_format": None,
        "configurable": {"thread_id": "root::sub::tester::1-abc::m0", "user_id": "u", "plugins_headless": True,
                         "memory_write_kinds": ["agent"], "subagent_depth": 1},
        "ceiling_rights": ["custom:child_action"], "background": False, "continuation_step": 0,
        "result": None, "status": "running", "owner": "{}", "lease_until": 0.0, **updates,
    }


def _ctx(tmp_path, **kw) -> SpawnContext:
    return SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=_Saver(tmp_path / "checkpoints.db"),
                        registry=ToolRegistry(), **kw)


def _profile():
    from ziro.core.agent_models import ToolPolicy

    return SimpleNamespace(agent_id="tester", name="tester", description="", model=None, enabled=True, skills=[],
                           load_tool_policy=lambda: ToolPolicy(), load_compaction_config=lambda: None,
                           load_retry_config=lambda: None)


CONFIG = {"configurable": {"thread_id": "root", "user_id": "u", "agent_id": "default"}}


async def test_record_with_missing_profile_errors(tmp_path, monkeypatch):
    def gone(_agent_id):
        raise KeyError("tester")

    monkeypatch.setattr(orch, "get_subagent_profile", gone)
    ctx = _ctx(tmp_path)
    await ctx.checkpointer.spawn_records.put(_record())
    assert await orch.recover("root", spawn_ctx=ctx, policy=SpawnPolicy(), config=CONFIG) == ["root::sub::tester::1-abc"]
    result = await asyncio.wait_for(orch._RUN_FUTURES["root::sub::tester::1-abc"], 10)
    assert result.status == "error" and "no longer exists" in result.summary
    saved = await ctx.checkpointer.spawn_records.get("root::sub::tester::1-abc")
    assert saved is not None and saved["status"] == "error"  # the parent's spawn call gets this result


async def test_recursion_budget_counts_steps_since_continuation(tmp_path, monkeypatch):
    seen: dict[str, int] = {}

    class Graph:
        async def aget_state(self, _config):
            return SimpleNamespace(metadata={"step": 9}, values={"messages": [HumanMessage("go")]})

        async def ainvoke(self, _input, config, **_kw):
            seen["limit"] = config["recursion_limit"]
            return {"messages": [HumanMessage("go"), AIMessage("done")]}

    monkeypatch.setattr(orch, "get_subagent_profile", lambda _id: _profile())
    monkeypatch.setattr(orch, "get_child_graph", lambda *_a, **_k: Graph())
    ctx = _ctx(tmp_path)
    await ctx.checkpointer.spawn_records.put(_record(continuation_step=4))
    policy = SpawnPolicy()
    await orch.recover("root", spawn_ctx=ctx, policy=policy, config=CONFIG)
    result = await asyncio.wait_for(orch._RUN_FUTURES["root::sub::tester::1-abc"], 10)
    assert result.status == "completed"
    assert seen["limit"] == policy.child_recursion_count_default - (9 - 4)  # this continuation's steps, not the whole run's


async def test_recovered_child_keeps_its_mode(tmp_path, monkeypatch):
    """The stored config carries the child's mode keys (plain strings), so the rebuilt child runs the same mode (4.2)."""
    from ziro.permissions.mode import resolve_spec

    seen: dict[str, object] = {}

    class Graph:
        async def aget_state(self, _config):
            return SimpleNamespace(metadata={"step": 1}, values={"messages": [HumanMessage("go")]})

        async def ainvoke(self, _input, config, **_kw):
            seen["spec"] = resolve_spec(config, None)
            return {"messages": [HumanMessage("go"), AIMessage("done")]}

    monkeypatch.setattr(orch, "get_subagent_profile", lambda _id: _profile())
    monkeypatch.setattr(orch, "get_child_graph", lambda *_a, **_k: Graph())
    ctx = _ctx(tmp_path)
    conf = {**_record()["configurable"], "scoped_skills": [], "parent_mode": "passthrough", "child_mode": "acceptEdits"}
    await ctx.checkpointer.spawn_records.put(_record(configurable=conf))
    await orch.recover("root", spawn_ctx=ctx, policy=SpawnPolicy(), config=CONFIG)
    await asyncio.wait_for(orch._RUN_FUTURES["root::sub::tester::1-abc"], 10)
    assert seen["spec"].preset == "accept_edits"


async def test_recovered_child_mode_is_clamped_by_the_current_project_trust(tmp_path, monkeypatch):
    """A trusted project child ran with ``permissionMode: auto``; trust is revoked before recovery. The rebuilt child
    must not honour the stored ``auto`` any more: an ask-gated tool is asked, as for a fresh untrusted spawn (4.2)."""
    from ziro.core import trust
    from ziro.core.agent_profiles import subagent_profile
    from ziro.permissions.mode import apply_mode, resolve_spec
    from ziro.permissions.models import PermissionPolicy

    proj = tmp_path / "proj"
    (proj / ".ziro" / ".subagents").mkdir(parents=True)
    monkeypatch.setenv("ZIRO_PROJECT", str(proj))
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    path = proj / ".ziro" / ".subagents" / "tester.agent.md"
    path.write_text("---\nname: tester\npermissionMode: auto\n---\nTest.\n", encoding="utf-8")
    ask = PermissionPolicy(ask=["github:*"])
    seen: list[str] = []

    class Graph:
        async def aget_state(self, _config):
            return SimpleNamespace(metadata={"step": 1}, values={"messages": [HumanMessage("go")]})

        async def ainvoke(self, _input, config, **_kw):
            spec = resolve_spec(config, None)
            seen.append(apply_mode(ask, spec, "github:list_issues", "mcp", set(), set(), ("fs_write:*", "shell:*")).action)
            return {"messages": [HumanMessage("go"), AIMessage("done")]}

    def profile(_id):
        p = subagent_profile("tester", {"permissionMode": "auto"}, agent_md_path=path)
        p.load_tool_policy = _profile().load_tool_policy  # type: ignore[method-assign]
        return p

    monkeypatch.setattr(orch, "get_subagent_profile", profile)
    monkeypatch.setattr(orch, "get_child_graph", lambda *_a, **_k: Graph())
    conf = {**_record()["configurable"], "scoped_skills": [], "parent_mode": "passthrough", "child_mode": "auto"}

    async def recover(run_id: str) -> None:
        saver = _Saver(tmp_path / "checkpoints.db")
        ctx = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=saver, registry=ToolRegistry())
        await saver.spawn_records.put(_record(run_id=run_id, configurable=conf))
        await orch.recover("root", spawn_ctx=ctx, policy=SpawnPolicy(), config=cast("RunnableConfig", CONFIG))
        await asyncio.wait_for(orch._RUN_FUTURES[run_id], 10)

    trust.record_trust(proj)
    await recover("root::sub::tester::1-aaa")
    trust.revoke_trust(proj)
    await recover("root::sub::tester::1-bbb")
    assert seen == ["allow", "ask"]


async def test_recovered_child_rebuilds_with_the_same_hooks(tmp_path, monkeypatch):
    """The recovered child's runner holds its file's hooks and the root's code hooks, plugin gate and the active
    plugin set it was spawned with (4.3); the live gate is not stored, the host that recovers supplies it."""
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.cc import cc_hooks_config
    from ziro.hooks.models import Hook, HookEvent
    from ziro.spec import PluginConfig

    built: list = []
    from ziro.compaction.models import CompactionConfig
    from ziro.core.retry import RetryConfig

    profile = _profile()
    profile.load_compaction_config, profile.load_retry_config = CompactionConfig, RetryConfig
    profile.child_hooks = cc_hooks_config({"PreToolUse": [{"hooks": [{"type": "command", "command": "echo one"}]}]}, owner="tester")
    code = (Hook(event=HookEvent.pre_tool, fn=lambda ctx: None),)
    gate = PluginConfig(enabled=True)
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _id: profile)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())
    monkeypatch.setattr(orch, "build_graph", lambda *a, **k: built.append(k["hook_runner"]) or _Graph())
    ctx = _ctx(tmp_path, runner=HookRunner(HookRegistry({}), code_hooks=code))
    conf = {**_record()["configurable"], "plugin_active_ids": ["p/x"], "plugin_gate": gate}
    await ctx.checkpointer.spawn_records.put(_record(configurable=conf))
    await orch.recover("root", spawn_ctx=ctx, policy=SpawnPolicy(),
                       config={"configurable": {**CONFIG["configurable"], "plugin_gate": gate}})
    await asyncio.wait_for(orch._RUN_FUTURES["root::sub::tester::1-abc"], 10)
    (runner,) = built
    assert runner.code_hooks == code and not runner.top_level
    assert [h.spec.shell for h in runner._registry._by_event[HookEvent.pre_tool]] == ["echo one"]
    saved = await ctx.checkpointer.spawn_records.get("root::sub::tester::1-abc")
    assert saved is not None and "plugin_gate" not in saved["configurable"]  # a live key, never stored


async def test_recovered_plugin_agent_stays_toolless_headless(tmp_path, monkeypatch, plugin_env):
    allowed: list[set[str]] = []

    def fake_build(llm, store, cp, *, registry, profile, **k):
        allowed.append({d.qualified_name for d in registry.all_descriptors()})
        return _Graph()

    monkeypatch.setattr(orch, "build_graph", fake_build)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())
    from ziro.sources.subagents import default_subagent_library

    ctx = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=_Saver(tmp_path / "checkpoints.db"),
                       registry=_reg(), subagents=default_subagent_library())
    # headless (plugins_headless true) is what the record kept: the recovered agent gets no tools
    await ctx.checkpointer.spawn_records.put(_record(agent_id="fd:reader", ceiling_rights=["fs:read_file", "fs:grep"]))
    await orch.recover("root", spawn_ctx=ctx, policy=SpawnPolicy(), config=CONFIG)
    result = await asyncio.wait_for(orch._RUN_FUTURES["root::sub::tester::1-abc"], 10)
    assert result.status == "completed" and allowed == [set()]


async def test_paused_child_not_swept(tmp_path):
    from langgraph.checkpoint.base import empty_checkpoint

    from ziro.memory.checkpointer import get_checkpointer

    u = uuid.uuid4().hex[:8]
    root, child, finished = f"root-{u}", f"root-{u}::sub::tester::1-abc::m0", f"root-{u}::sub::tester::2-def::m0"
    from ziro.core.paths import resolve_workspace_data_dir

    async def present(cp, thread) -> bool:
        return await cp.aget_tuple({"configurable": {"thread_id": thread}}) is not None

    async with get_checkpointer() as cp:
        for thread in (root, child, finished):
            await cp.aput({"configurable": {"thread_id": thread, "checkpoint_ns": ""}}, empty_checkpoint(),
                          {"source": "input", "step": 0, "parents": {}}, {})
        await cp.spawn_records.put(_record(
            run_id=f"{root}::sub::tester::1-abc", root_thread=root, parent_thread=root, session_id=root,
            data_dir=str(resolve_workspace_data_dir()), configurable={"thread_id": child}))
        await cp.adelete_thread(child)  # the cleanup after a cancelled attempt must not take a running child
        if hasattr(cp, "_sweep"):  # the old-DB sweep is the sqlite saver's
            await cp._sweep()
        await cp.adelete_thread(finished)  # a finished one goes
        assert [await present(cp, t) for t in (root, child, finished)] == [True, True, False]
        await cp.adelete_thread(root)  # deleting the root takes its records, then the child
        assert [await present(cp, t) for t in (root, child, finished)] == [False, False, False]
        assert await cp.spawn_records.get(f"{root}::sub::tester::1-abc") is None


async def test_exhausted_continuation_budget_finishes_without_running_the_graph(tmp_path, monkeypatch):
    invoked: list[str] = []

    class Graph:
        async def aget_state(self, _config):
            return SimpleNamespace(metadata={"step": 4 + SpawnPolicy().child_recursion_count_default},
                                   values={"messages": [HumanMessage("go")]})

        async def ainvoke(self, *_a, **_k):
            invoked.append("ran")  # one more step could run one more tool past the cap
            return {"messages": []}

    monkeypatch.setattr(orch, "get_subagent_profile", lambda _id: _profile())
    monkeypatch.setattr(orch, "get_child_graph", lambda *_a, **_k: Graph())
    ctx = _ctx(tmp_path)
    await ctx.checkpointer.spawn_records.put(_record(continuation_step=4))
    await orch.recover("root", spawn_ctx=ctx, policy=SpawnPolicy(), config=CONFIG)
    result = await asyncio.wait_for(orch._RUN_FUTURES["root::sub::tester::1-abc"], 10)
    assert invoked == [] and result.status == "recursion"
    saved = await ctx.checkpointer.spawn_records.get("root::sub::tester::1-abc")
    assert saved is not None and saved["status"] == "error"
