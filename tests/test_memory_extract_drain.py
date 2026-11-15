"""C4: pending extractions are drained wherever a graph loop ends."""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.memory.extract import pending_extractions, schedule_extraction
from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


@pytest.fixture(autouse=True)
def _no_heavy_warmup(monkeypatch):
    from ziro.core.embeddings import EmbeddingsProvider

    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


class _Slow:
    """A pending extraction: sleeps 0.2 s, then records that it finished."""

    def __init__(self) -> None:
        self.done = False

    async def __call__(self) -> None:
        await asyncio.sleep(0.2)
        self.done = True

    def schedule(self, thread_id: str = "t") -> None:
        schedule_extraction(thread_id, self())


def _runner(cls=None):
    from ziro.runtime.runner import TurnRunner

    return (cls or TurnRunner)(
        "alice", agent=None, thread_id=None, interactive=False,
        profile=SpecProfile(AgentSpec(name="drain")), llm=_fake_llm(),
        store=InMemoryStore(), checkpointer=MemorySaver(),
    )


async def test_session_teardown_drains():
    slow = _Slow()
    async with _runner().session():
        slow.schedule()
        assert pending_extractions() == 1 and not slow.done
    assert pending_extractions() == 0 and slow.done


async def test_print_once_drains(monkeypatch):
    import ziro.runtime.runner as runner_mod

    slow = _Slow()

    class _Runner(runner_mod.TurnRunner):
        def __init__(self, *args, **kwargs):
            kwargs.update(
                profile=SpecProfile(AgentSpec(name="drain")),
                llm=_fake_llm(),
                store=InMemoryStore(),
                checkpointer=MemorySaver(),
            )
            super().__init__(*args, **kwargs)

        async def run_turn(self, *args, **kwargs):
            slow.schedule(self.thread_id)
            return await super().run_turn(*args, **kwargs)

    monkeypatch.setattr(runner_mod, "TurnRunner", _Runner)
    out = await runner_mod.print_once(user_id="u", message="hi", thread_id=None, agent=None, attach=None)
    assert out["reply"] == "pong"
    assert pending_extractions() == 0 and slow.done


async def test_chat_once_runs_through_print_once(monkeypatch):
    import ziro.runtime.runner as runner_mod
    from ziro_cli.cli import chat_once

    calls: list[dict] = []

    async def spy(**kwargs):
        calls.append(kwargs)
        return {"reply": "ok"}

    monkeypatch.setattr(runner_mod, "print_once", spy)
    assert await chat_once.run("u", "hi", None) == {"reply": "ok"}
    assert len(calls) == 1 and calls[0]["message"] == "hi"


async def test_agent_aclose_drains():
    from ziro import create_agent

    slow = _Slow()
    agent = create_agent(llm=_fake_llm(), memory=InMemoryStore(), checkpointer=MemorySaver(), user="alice")
    async with agent:
        slow.schedule()
    assert pending_extractions() == 0 and slow.done


async def test_worker_run_one_drains_its_job(monkeypatch):
    import ziro.core.agent_profiles as ap_mod
    import ziro.core.config as config_mod
    import ziro.graph.graph as graph_mod
    import ziro.io.attachments as attach_mod
    import ziro.tools.bootstrap as bootstrap_mod
    import ziro.tools.mcp_manager as mcp_mod
    from langchain_core.messages import HumanMessage

    from ziro.queue.models import QueueConfig
    from ziro.queue.worker import JobRegistry, WorkerPool
    from ziro.tools.mcp_models import McpSelector

    slow = _Slow()

    class _FakeProfile:
        def __init__(self, agent_id):
            self.agent_id = agent_id
            self.model = None
            self.provider = None

        def load_mcp_config(self):
            return McpSelector()

        def load_attachment_config(self):
            return object()

        def load_fs_config(self):
            return object()

    class _FakeMcp:
        def __init__(self, *a, **k):
            pass

        async def connect_all(self):
            pass

        async def aclose(self):
            pass

    class _FakeGraph:
        async def ainvoke(self, invoke_input, cfg, durability=None):
            slow.schedule(cfg["configurable"]["thread_id"])
            schedule_extraction("another-job", asyncio.sleep(30))
            return {"messages": [AIMessage(content="ok")]}

    monkeypatch.setattr(ap_mod, "get_agent_profile", lambda aid: _FakeProfile(aid))
    monkeypatch.setattr(config_mod, "get_agent_llm", lambda profile: object())
    monkeypatch.setattr(bootstrap_mod, "build_local_registry", lambda store, profile=None: object())
    monkeypatch.setattr(mcp_mod, "McpManager", _FakeMcp)
    monkeypatch.setattr(
        graph_mod, "build_graph", lambda llm, store, cp, *, registry, profile, **kw: _FakeGraph()
    )
    monkeypatch.setattr(attach_mod, "build_turn", lambda m, a, c, f, t: (HumanMessage(content=m), []))

    class _Item:
        def __init__(self, value):
            self.value = value

    class FakeStore:
        def __init__(self):
            self._data = {}

        def put(self, namespace, key, value):
            self._data.setdefault(namespace, {})[key] = dict(value)

        def get(self, namespace, key):
            bucket = self._data.get(namespace, {})
            return _Item(bucket[key]) if key in bucket else None

        def search(self, namespace):
            return [_Item(v) for v in self._data.get(namespace, {}).values()]

    store = FakeStore()
    pool = WorkerPool(QueueConfig(enabled=True, workers=1, max_depth=8), JobRegistry(store), store=store, checkpointer=None)
    job = await pool.submit(user_id="u1", agent_id="default", message="a", thread_id="job-thread", flavour="chat")
    await pool._run_one(job)

    # This job's tasks are drained; another job's task on the same loop is left alone.
    assert pending_extractions("job-thread") == 0 and slow.done
    assert pending_extractions("another-job") == 1
    from ziro.memory.extract import drain_extractions

    await drain_extractions(timeout=0.01)


async def test_run_scenarios_drains(monkeypatch, tmp_path):
    import contextlib

    from ziro_cli.cli import run_scenarios as rs

    slow = _Slow()
    scenario = tmp_path / "S001.json"
    scenario.write_text("[]")

    @contextlib.asynccontextmanager
    async def checkpointer():
        yield MemorySaver()

    async def no_mcp():
        return []

    async def fake_run_scenario(graph, handler, path, session_id, user_id, outdir):
        slow.schedule(session_id)
        return {"scenario_id": "S001", "turns": 0, "out_path": "", "session_id": session_id}

    monkeypatch.setattr(rs, "get_langfuse_handler", lambda: None)
    monkeypatch.setattr(rs, "get_llm", lambda: _fake_llm())
    monkeypatch.setattr(rs, "get_checkpointer", checkpointer)
    monkeypatch.setattr(rs, "get_store", contextlib.contextmanager(lambda: (yield InMemoryStore())))
    monkeypatch.setattr(rs, "build_local_registry", lambda store: object())
    monkeypatch.setattr(rs, "build_mcp_tools", no_mcp)
    monkeypatch.setattr(rs, "ingest_mcp_tools", lambda registry, tools: None)
    monkeypatch.setattr(rs, "build_graph", lambda *a, **k: object())
    monkeypatch.setattr(rs, "run_scenario", fake_run_scenario)
    out = await rs.run(str(scenario), None, "t", 1, "u", str(tmp_path))
    assert len(out) == 1
    assert pending_extractions() == 0 and slow.done


def test_repl_drains_on_exit():
    """The rich REPL cannot be driven without a TTY, so check its exit path statically."""
    import inspect

    from ziro_cli import main as main_mod

    source = inspect.getsource(main_mod.chat)
    assert source.index("drain_extractions") < source.index("Goodbye")
