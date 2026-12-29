"""#239: every job row is listed and recovered, and old finished ones are reaped with their media."""
from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.sqlite import SqliteStore

from ziro.io import media_store
from ziro.queue.models import JobStatus, QueueConfig, QueuedJob
from ziro.queue.worker import JobRegistry, WorkerPool
from ziro.state.snapshot import thread_config


@pytest.fixture()
def ws(tmp_path, monkeypatch) -> Path:
    (tmp_path / "ws").mkdir()
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    return (tmp_path / "ws").resolve()


@pytest.fixture()
def store(tmp_path) -> Iterator[SqliteStore]:
    with SqliteStore.from_conn_string(str(tmp_path / "store.db")) as s:
        s.setup()
        yield s


def _ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _job(ws: Path, job_id: str, *, age: float = 30, status: JobStatus = JobStatus.DONE, user: str = "u",
         thread: str | None = None, **extra: object) -> QueuedJob:
    fields: dict[str, object] = {
        "job_id": job_id, "user_id": user, "agent_id": "a", "thread_id": thread or f"job::{user}::{job_id}",
        "message": "m", "status": status, "workspace": str(ws), "created_at": _ago(age),
        "finished_at": _ago(age) if status in (JobStatus.DONE, JobStatus.ERROR, JobStatus.REJECTED) else None,
    }
    return QueuedJob.model_validate({**fields, **extra})


async def _seed(store: SqliteStore, *jobs: QueuedJob) -> JobRegistry:
    for job in jobs:
        await JobRegistry(store).create(job)
    return JobRegistry(store)  # a new process: nothing cached


def _ids(reg: JobRegistry, user: str = "u") -> set[str]:
    return {j.job_id for j in reg.list(user)}


async def _chat(saver: MemorySaver, thread: str) -> Path:
    """A checkpoint and a stored image for ``thread``; returns its media folder."""
    config = {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
    await saver.aput(config, empty_checkpoint(), {"source": "input", "step": 0, "parents": {}}, {})  # type: ignore[arg-type]
    media_store.put(b"image", ".png", thread)
    return media_store.media_root() / media_store.thread_dir(thread)


async def _reap(reg: JobRegistry, saver: MemorySaver, cfg: QueueConfig | None = None) -> int:
    return await reg.reap(cfg or QueueConfig(), "u", checkpointer=saver)


def _pool(reg: JobRegistry, store: SqliteStore, saver: MemorySaver, monkeypatch, **cfg: object) -> WorkerPool:
    async def nothing(self: WorkerPool, job: QueuedJob) -> None:
        pass

    monkeypatch.setattr(WorkerPool, "_run_one", nothing)
    return WorkerPool(QueueConfig.model_validate(cfg), reg, store=store, checkpointer=saver)


def _queued(pool: WorkerPool) -> list[str]:
    return [j.job_id for j in list(pool._queue._queue)]  # type: ignore[attr-defined]


# --- listing and recovery -------------------------------------------------------------------------------


async def test_list_returns_more_than_ten_jobs(ws, store):
    reg = await _seed(store, *[_job(ws, f"j{i:03}", age=300 - i) for i in range(230)])
    assert [j.job_id for j in reg.list("u")] == [f"j{i:03}" for i in range(230)]  # oldest first


def test_list_drops_row_repeated_across_pages(ws):
    """Another process writes between two pages and shifts a row into the next one."""
    values = [_job(ws, name).to_value() for name in ("a", "b", "b", "c")]

    class Shifting:
        def search(self, namespace, limit=10, offset=0):
            pages = {0: values[:2], 2: values[2:]}
            return [type("Item", (), {"value": v}) for v in pages.get(offset, [])]

    assert sorted(j.job_id for j in JobRegistry(Shifting()).list("u")) == ["a", "b", "c"]  # type: ignore[arg-type]


async def test_recover_requeues_more_than_ten_jobs_oldest_first(ws, store):
    reg = await _seed(store, *[_job(ws, f"j{i:02}", age=1 - i / 100, status=JobStatus.QUEUED) for i in range(25)])
    recovered = await reg.recover(QueueConfig(), "u")
    assert [j.job_id for j in recovered] == [f"j{i:02}" for i in range(25)]


@pytest.mark.parametrize("reserve,queued", [(0, ["j0", "j1", "j2"]), (1, ["j0", "j1"])])
async def test_recovery_leaves_room_for_the_job_being_submitted(ws, store, monkeypatch, reserve, queued):
    reg = await _seed(store, *[_job(ws, f"j{i}", age=1 - i / 10, status=JobStatus.QUEUED) for i in range(5)])
    pool = _pool(reg, store, MemorySaver(), monkeypatch, max_depth=3, workers=1)
    await pool.start("u", reserve=reserve)
    assert _queued(pool) == queued  # the newest are the ones refused
    assert {j.job_id for j in reg.list("u") if j.status is JobStatus.REJECTED} == {f"j{i}" for i in range(5)} - set(queued)
    if reserve:
        job = await pool.submit(user_id="u", agent_id="a", message="new", workspace=str(ws))
        assert job.status is JobStatus.QUEUED
    await pool.stop()


async def test_rejected_job_gets_finish_time(ws, store):
    job = _job(ws, "r", status=JobStatus.QUEUED)
    reg = await _seed(store, job)
    assert (await reg.mark(job, JobStatus.REJECTED)).finished_at
