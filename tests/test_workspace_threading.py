import json

from langchain_core.messages import AIMessage, HumanMessage

from ziro.memory.models import MemoryConfig
from ziro.memory.scopes import agent_scope
from ziro.memory.ziro_provider import agent_layers
from ziro.queue.models import QueuedJob
from ziro.queue.models import QueueConfig
from ziro.queue.worker import JobRegistry, WorkerPool


class Item:
    def __init__(self, value):
        self.value = value


def _job(**values):
    return QueuedJob(
        job_id="j",
        user_id="u1",
        agent_id="coder",
        thread_id="t",
        message="m",
        created_at="2026-01-01T00:00:00+00:00",
        **values,
    )


def test_queued_job_workspace_roundtrip_and_legacy_none():
    job = _job(workspace="/w")
    assert QueuedJob.from_item(Item(job.to_value())).workspace == "/w"
    legacy = job.to_value()
    legacy.pop("workspace")
    assert QueuedJob.from_item(Item(legacy)).workspace is None


def test_queue_job_and_interactive_turn_share_namespace(tmp_path):
    job = _job(workspace=str(tmp_path))
    pool = WorkerPool(QueueConfig(), JobRegistry(object()), store=object(), checkpointer=None)
    _, config = pool._job_config(job)
    interactive = {"user_id": "u1", "agent_id": job.agent_id, "flavour": None, "workspace": str(tmp_path)}
    assert agent_layers(agent_scope(config["configurable"]), MemoryConfig()) == agent_layers(
        agent_scope(interactive), MemoryConfig()
    )


def test_job_without_workspace_has_no_key():
    pool = WorkerPool(QueueConfig(), JobRegistry(object()), store=object(), checkpointer=None)
    _, config = pool._job_config(_job())
    assert "workspace" not in config["configurable"]


async def test_worker_submit_persists_workspace(tmp_path):
    from langgraph.store.memory import InMemoryStore

    store = InMemoryStore()
    registry = JobRegistry(store)
    pool = WorkerPool(QueueConfig(), registry, store=store, checkpointer=None)
    job = await pool.submit(user_id="u1", agent_id="coder", message="m", workspace=str(tmp_path))
    assert registry.get("u1", job.job_id).workspace == str(tmp_path)


async def test_scenario_config_has_workspace(tmp_path, monkeypatch):
    from ziro.core.paths import resolve_workspace_root
    from ziro_cli.cli.run_scenarios import run_scenario

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"scenario_id": "s", "conversation": [{"speaker": "user", "text": "hi"}]}))

    class Graph:
        config = None

        async def ainvoke(self, state, *, config):
            self.config = config
            return {"messages": [HumanMessage(content="hi"), AIMessage(content="hello")]}

    graph = Graph()
    await run_scenario(graph, None, str(scenario), "thread", "u1", str(tmp_path / "out"))
    assert graph.config["configurable"]["workspace"] == str(resolve_workspace_root())
