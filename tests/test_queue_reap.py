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


async def _chat(saver: MemorySaver, thread: str, *, age: float = 30.001) -> Path:
    """A checkpoint and a stored image for ``thread``; returns its media folder."""
    config = {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
    checkpoint = empty_checkpoint()
    checkpoint["ts"] = _ago(age)
    await saver.aput(config, checkpoint, {"source": "input", "step": 0, "parents": {}}, {})  # type: ignore[arg-type]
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


# --- reaping ---------------------------------------------------------------------------------------------


async def test_old_done_job_and_media_removed(ws, store):
    saver = MemorySaver()
    reg = await _seed(store, _job(ws, "d"), _job(ws, "e", status=JobStatus.ERROR))
    media = await _chat(saver, "job::u::d")
    assert await _reap(reg, saver) == 2
    assert _ids(reg) == set() and reg.get("u", "d") is None
    assert not media.exists() and await saver.aget_tuple(thread_config("job::u::d")) is None


async def test_reap_removes_old_rows_behind_many_new_ones(ws, store):
    old = [_job(ws, f"old{i:02}", age=30) for i in range(15)]
    new = [_job(ws, f"new{i:02}", age=0) for i in range(15)]
    reg = await _seed(store, *old, *new)  # the new ones are written last: the store lists them first
    assert await _reap(reg, MemorySaver()) == 15
    assert _ids(reg) == {j.job_id for j in new}


async def test_old_rejected_row_without_finish_time_reaped(ws, store):
    reg = await _seed(store, _job(ws, "r", status=JobStatus.REJECTED, finished_at=None))
    assert await _reap(reg, MemorySaver()) == 1


async def test_recent_job_kept(ws, store):
    saver = MemorySaver()
    reg = await _seed(store, _job(ws, "young", age=6), _job(ws, "late", age=30, finished_at=_ago(1)),
                      _job(ws, "odd", created_at="not a time", finished_at=None))
    media = await _chat(saver, "job::u::young")
    assert await _reap(reg, saver) == 0
    assert _ids(reg) == {"young", "late", "odd"} and media.exists()


async def test_running_and_queued_never_reaped(ws, store):
    saver = MemorySaver()
    reg = await _seed(store, _job(ws, "q", age=900, status=JobStatus.QUEUED),
                      _job(ws, "run", age=900, status=JobStatus.RUNNING))
    media = await _chat(saver, "job::u::run")
    assert await _reap(reg, saver) == 0
    assert _ids(reg) == {"q", "run"} and media.exists()


@pytest.mark.parametrize("thread", ["main", "my::thread", "job::other::abc"])
async def test_job_on_host_thread_keeps_thread(ws, store, thread):
    saver = MemorySaver()
    reg = await _seed(store, _job(ws, "h", thread=thread))
    media = await _chat(saver, thread)
    assert await _reap(reg, saver) == 1  # only the row goes
    assert media.exists() and await saver.aget_tuple(thread_config(thread)) is not None


async def test_other_users_jobs_untouched(ws, store):
    saver = MemorySaver()
    reg = await _seed(store, _job(ws, "mine"), _job(ws, "theirs", user="v"))
    media = await _chat(saver, "job::v::theirs")
    assert await _reap(reg, saver) == 1
    assert _ids(reg, "v") == {"theirs"} and media.exists()


async def test_other_workspaces_jobs_untouched(ws, store, tmp_path):
    saver = MemorySaver()
    reg = await _seed(store, _job(tmp_path / "elsewhere", "far"), _job(ws, "none", workspace=None))
    media = await _chat(saver, "job::u::far")
    assert await _reap(reg, saver) == 0
    assert _ids(reg) == {"far", "none"} and media.exists()


async def test_thread_shared_with_a_recent_job_is_kept(ws, store):
    saver = MemorySaver()
    reg = await _seed(store, _job(ws, "first", thread="job::u::t"), _job(ws, "second", age=0, thread="job::u::t"))
    media = await _chat(saver, "job::u::t")
    assert await _reap(reg, saver) == 1
    assert _ids(reg) == {"second"} and media.exists()


@pytest.mark.parametrize("age", [1, 20])
async def test_job_chat_used_again_after_the_job_is_kept(ws, store, age):
    """The user went on in a finished job's chat: it is theirs now, however long ago that was."""
    saver = MemorySaver()
    reg = await _seed(store, _job(ws, "d"))
    media = await _chat(saver, "job::u::d", age=age)
    assert await _reap(reg, saver) == 1  # only the row goes
    assert _ids(reg) == set() and media.exists()
    assert await saver.aget_tuple(thread_config("job::u::d")) is not None


async def test_job_chat_about_to_be_continued_is_kept(ws, store, monkeypatch):
    """``--submit --thread <old job's chat>``: the pool starts, and reaps, before the new job is written."""
    saver = MemorySaver()
    reg = await _seed(store, _job(ws, "d"))
    media = await _chat(saver, "job::u::d")
    pool = _pool(reg, store, saver, monkeypatch)
    await pool.start("u", reserve=1, keep_thread="job::u::d")
    await pool.stop()
    assert _ids(reg) == set() and media.exists()  # the old row goes, the chat stays
    assert await saver.aget_tuple(thread_config("job::u::d")) is not None


@pytest.mark.parametrize("ttl", ["0", "-1", '"7"', "true", "null"])
async def test_ttl_zero_keeps_everything(ws, store, ttl):
    """``null`` falls back to the agent's value, here 0 too. A value that is no number deletes nothing."""
    (ws.parent / "home").mkdir()
    (ws.parent / "home" / "settings.yaml").write_text(f"resources: {{jobs: {{result_ttl_days: {ttl}}}}}\n")
    reg = await _seed(store, _job(ws, "d", age=900))
    assert await _reap(reg, MemorySaver(), QueueConfig(result_ttl_days=0)) == 0
    assert _ids(reg) == {"d"}


async def test_documented_ttl_setting_is_used(ws, store):
    (ws.parent / "home").mkdir()
    (ws.parent / "home" / "settings.yaml").write_text("resources: {jobs: {result_ttl_days: 100}}\n")
    reg = await _seed(store, _job(ws, "kept", age=30), _job(ws, "gone", age=200))
    assert await _reap(reg, MemorySaver()) == 1
    assert _ids(reg) == {"kept"}


async def test_untrusted_project_cannot_change_job_ttl(ws, store):
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.core.resources import job_setting

    (ws / ".ziro" / "agents" / "default").mkdir(parents=True)
    (ws / ".ziro" / "settings.yaml").write_text("resources: {jobs: {result_ttl_days: 1}}\n")
    (ws / ".ziro" / "agents" / "default" / "settings.yaml").write_text("queue: {result_ttl_days: 1}\n")
    assert job_setting(QueueConfig(), "result_ttl_days") == 7
    assert get_agent_profile("default").load_queue_config().result_ttl_days == 7
    reg = await _seed(store, _job(ws, "d", age=3))
    assert await _reap(reg, MemorySaver()) == 0


async def test_reap_failure_does_not_block_start(ws, store, monkeypatch):
    from ziro.memory import checkpointer

    saver = MemorySaver()
    reg = await _seed(store, _job(ws, "bad"), _job(ws, "good"))
    real = checkpointer.delete_thread

    async def fails_once(thread_id, **kwargs):
        if thread_id.endswith("bad"):
            raise OSError("disk")
        return await real(thread_id, **kwargs)

    monkeypatch.setattr(checkpointer, "delete_thread", fails_once)
    pool = _pool(reg, store, saver, monkeypatch)
    await pool.start("u")
    assert _ids(reg) == {"bad"} and pool._workers  # the failed one stays for the next start
    await pool.stop()

    async def broken(self, *args, **kwargs):
        raise RuntimeError("reap")

    monkeypatch.setattr(JobRegistry, "reap", broken)
    await pool.start("u")
    assert pool._workers
    await pool.stop()
