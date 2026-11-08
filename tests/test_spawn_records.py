"""Spawn records: the same contract on SQLite and (with ``DATABASE_URL``) on Postgres."""

from __future__ import annotations

import os
import time
import uuid

import pytest

from ziro.graph.approvals import LIVE_KEYS
from ziro.subagents.records import PostgresSpawnRecords, SqliteSpawnRecords

DATABASE_URL = os.getenv("DATABASE_URL")
BACKENDS = ["sqlite", pytest.param("postgres", marks=pytest.mark.skipif(not DATABASE_URL, reason="requires DATABASE_URL"))]


@pytest.fixture(params=BACKENDS)
def backend(request, tmp_path, monkeypatch):
    """A store, plus the root thread id its rows use (unique: the Postgres table outlives a test)."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    root = f"root-{uuid.uuid4().hex[:8]}"
    store = PostgresSpawnRecords(str(DATABASE_URL)) if request.param == "postgres" else SqliteSpawnRecords(tmp_path / "checkpoints.db")
    yield store, root
    if request.param == "postgres":
        import psycopg

        with psycopg.connect(str(DATABASE_URL)) as db:
            db.execute("DELETE FROM spawn_record WHERE root_thread=%s", (root,))


def _record(root: str, **updates):
    return {
        "run_id": f"{root}::sub::scout::1-abc", "data_dir": "/tmp/data", "user_id": "u", "session_id": "s",
        "root_thread": root, "parent_thread": root, "parent_ai_message_id": "msg",
        "parent_position": 2, "task_index": 0, "parent_agent_id": "default", "agent_id": "scout",
        "task": "look", "depth": 1, "attempt": 0, "model": "m", "provider": "p",
        "route": None, "effort": None, "response_format": {"type": "object"},
        "configurable": {"thread_id": f"{root}::sub::scout::1-abc::m0", "ask_human": object(), "_wait_clock": object(),
                         "memory_write_kinds": ["agent"]},
        "ceiling_rights": ["fs:read_file"], "background": True, "continuation_step": 0,
        "result": None, "status": "running", "owner": "owner-a", "lease_until": 0,
        **updates,
    }


async def test_record_round_trip(backend):
    store, root = backend
    record = _record(root)
    await store.put(record)
    saved = await store.get(record["run_id"])
    assert saved == {**record, "configurable": {k: v for k, v in record["configurable"].items() if k in
                     {"thread_id", "memory_write_kinds"}}, "created_at": saved["created_at"]}


async def test_stored_config_keys_match_child_config_minus_live(backend):
    store, root = backend
    child_config = {"configurable": {"thread_id": "child", **{key: object() for key in LIVE_KEYS}}}
    await store.put(_record(root, configurable=child_config["configurable"]))
    saved = await store.get(_record(root)["run_id"])
    assert set(saved["configurable"]) == set(child_config["configurable"]) - LIVE_KEYS


async def test_find_by_call(backend):
    store, root = backend
    await store.put(_record(root))
    assert (await store.find_by_call(root, "msg", 2, 0))["run_id"] == _record(root)["run_id"]
    assert await store.find_by_call(root, "msg", 2, 1) is None


async def test_result_is_json_and_fenced_by_owner(backend):
    store, root = backend
    run_id = _record(root)["run_id"]
    await store.put(_record(root))
    assert not await store.set_result(run_id, "someone-else", "done", {"summary": "late"})
    assert await store.set_result(run_id, "owner-a", "done", {"summary": "ok", "artifacts": ["a"], "n": 1})
    saved = await store.get(run_id)
    assert saved["status"] == "done" and saved["result"] == {"summary": "ok", "artifacts": ["a"], "n": 1}


async def test_continuation_and_background_are_saved_by_the_owner_only(backend):
    store, root = backend
    run_id = _record(root)["run_id"]
    await store.put(_record(root, background=False))
    assert not await store.set_continuation(run_id, "someone-else", 7)
    assert await store.set_continuation(run_id, "owner-a", 7)
    assert not await store.set_background(run_id, "someone-else", True)
    assert await store.set_background(run_id, "owner-a", True)
    saved = await store.get(run_id)
    assert saved["continuation_step"] == 7 and saved["background"] in (True, 1)


async def test_lease_renew_and_takeover(backend):
    store, root = backend
    run_id = _record(root)["run_id"]
    await store.put(_record(root, lease_until=time.time() + 1000))
    assert store.renew_lease(run_id, "owner-a") and not store.renew_lease(run_id, "owner-b")
    assert not store.try_take(run_id, "owner-b")  # live lease, owner not known dead
    assert store.try_take(run_id, "owner-b", dead_owner="owner-a")  # a provably dead owner is taken at once
    assert not store.renew_lease(run_id, "owner-a")
    await store.put(_record(root, owner="owner-b", lease_until=time.time() - 5))
    assert store.try_take(run_id, "owner-c")  # an expired lease is taken
    assert (await store.get(run_id))["owner"] == "owner-c"


async def test_root_lease_claim_and_finish(backend):
    store, root = backend
    info = {"data_dir": "/tmp/data", "user_id": "u", "session_id": root}
    assert store.claim_root(root, "a", info)
    assert store.claim_root(root, "a", info)  # the owner re-claims
    assert not store.claim_root(root, "b", info)  # a live lease is not taken by a claim
    assert await store.running_for_root(root, "/tmp/data", "u") == []  # the root's own row is never a child
    assert not store.finish_root(root, "b") and store.finish_root(root, "a")
    assert store.claim_root(root, "b", info)  # a finished turn's lease is free


async def test_running_for_root_is_scoped_and_child_threads_are_listed(backend):
    store, root = backend
    await store.put(_record(root))
    await store.put(_record(root, run_id=f"{root}::other", data_dir="/elsewhere"))
    assert [r["run_id"] for r in await store.running_for_root(root, "/tmp/data", "u")] == [_record(root)["run_id"]]
    assert await store.running_for_root(root, "/tmp/data", "someone") == []
    assert _record(root)["configurable"]["thread_id"] in await store.running_child_threads()


async def test_delete_root_is_scoped_to_its_workspace_and_user(backend):
    store, root = backend
    await store.put(_record(root))
    await store.put(_record(root, run_id=f"{root}::elsewhere", data_dir="/elsewhere"))
    await store.put(_record(root, run_id=f"{root}::other-user", user_id="someone"))
    await store.delete_root(root, "/tmp/data", "u")
    assert await store.get(_record(root)["run_id"]) is None
    assert await store.get(f"{root}::elsewhere") is not None and await store.get(f"{root}::other-user") is not None
    await store.delete_root(root, "/elsewhere")
    assert await store.get(f"{root}::elsewhere") is None and await store.get(f"{root}::other-user") is not None


async def test_delete_root_removes_records_before_checkpoints(tmp_path, monkeypatch):
    """Deleting a root thread deletes its records first, then its checkpoints, and a child's thread goes too."""
    from langgraph.checkpoint.base import empty_checkpoint

    from ziro.memory.checkpointer import get_checkpointer

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    root = f"root-{uuid.uuid4().hex[:8]}"
    child = f"{root}::sub::scout::1-abc::m0"
    async with get_checkpointer() as cp:
        for thread in (root, child):
            await cp.aput({"configurable": {"thread_id": thread, "checkpoint_ns": ""}}, empty_checkpoint(),
                          {"source": "input", "step": 0, "parents": {}}, {})
        from ziro.core.paths import resolve_workspace_data_dir

        await cp.spawn_records.put(_record(root, data_dir=str(resolve_workspace_data_dir()), status="done"))
        seen: list[bool] = []
        real = cp.spawn_records.delete_root

        async def spy(*args, **kwargs):
            seen.append(await cp.aget_tuple({"configurable": {"thread_id": root}}) is not None)  # checkpoint still there
            await real(*args, **kwargs)

        cp.spawn_records.delete_root = spy
        await cp.adelete_thread(root)
        assert seen == [True]  # the records went while the checkpoints still existed
        assert await cp.spawn_records.get(_record(root)["run_id"]) is None
        for thread in (root, child):
            assert await cp.aget_tuple({"configurable": {"thread_id": thread}}) is None


async def test_running_child_threads_lists_threads_to_preserve(tmp_path):
    store = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    await store.put(_record("root"))
    assert await store.running_child_threads() == {"root::sub::scout::1-abc::m0"}


@pytest.mark.skipif(not DATABASE_URL, reason="requires DATABASE_URL")
async def test_postgres_retaining_saver_deletes_sub_threads(tmp_path, monkeypatch):
    from langgraph.checkpoint.base import empty_checkpoint
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from ziro.memory.checkpointer import get_checkpointer

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    u = uuid.uuid4().hex[:8]
    root, lookalike = f"p{u}_b", f"p{u}xb"  # "_" is a LIKE wildcard: the lookalike must survive
    threads = {
        "root": root, "child": f"{root}::sub::coder::1-abc::m0", "grandchild": f"{root}::sub::coder::1-abc::m0::sub::x::1-d::m0",
        "lookalike": lookalike, "lookalike_child": f"{lookalike}::sub::coder::1-abc::m0",
    }
    async with get_checkpointer() as cp:
        assert isinstance(cp, AsyncPostgresSaver)  # build_graph needs a real saver, not a wrapper
        for thread in threads.values():
            await cp.aput({"configurable": {"thread_id": thread, "checkpoint_ns": ""}}, empty_checkpoint(),
                          {"source": "input", "step": 0, "parents": {}}, {})
        await cp.adelete_thread(root)
        alive = {name: await cp.aget_tuple({"configurable": {"thread_id": t}}) is not None for name, t in threads.items()}
        await cp.adelete_thread(lookalike)
    assert alive == {"root": False, "child": False, "grandchild": False, "lookalike": True, "lookalike_child": True}
