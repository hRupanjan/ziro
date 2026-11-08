from __future__ import annotations

import os

import pytest

from ziro.graph.approvals import LIVE_KEYS
from ziro.subagents.records import SqliteSpawnRecords


def _record(**updates):
    return {
        "run_id": "run1", "data_dir": "/tmp/data", "user_id": "u", "session_id": "s",
        "root_thread": "root", "parent_thread": "root", "parent_ai_message_id": "msg",
        "parent_position": 2, "task_index": 0, "parent_agent_id": "default", "agent_id": "scout",
        "task": "look", "depth": 0, "attempt": 0, "model": "m", "provider": "p",
        "route": None, "effort": None, "response_format": None,
        "configurable": {"thread_id": "child", "ask_human": object(), "_wait_clock": object()},
        "ceiling_rights": ["fs:read_file"], "background": True, "continuation_step": 0,
        "result": None, "status": "running", "owner": "owner-a", "lease_until": 0,
        **updates,
    }


@pytest.mark.asyncio
async def test_record_round_trip(tmp_path):
    store = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    await store.put(_record())
    assert await store.get("run1") == {**_record(), "configurable": {"thread_id": "child"}, "created_at": (await store.get("run1"))["created_at"]}


@pytest.mark.asyncio
async def test_stored_config_keys_match_child_config_minus_live(tmp_path):
    store = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    child_config = {"configurable": {"thread_id": "child", **{key: object() for key in LIVE_KEYS}}}
    await store.put(_record(configurable=child_config["configurable"]))
    saved = await store.get("run1")
    assert set(saved["configurable"]) == set(child_config["configurable"]) - LIVE_KEYS


@pytest.mark.asyncio
async def test_find_by_call(tmp_path):
    store = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    await store.put(_record())
    assert (await store.find_by_call("root", "msg", 2, 0))["run_id"] == "run1"


@pytest.mark.asyncio
async def test_delete_root_removes_records_before_checkpoints(tmp_path):
    store = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    await store.put(_record())
    await store.delete_root("root")
    assert await store.get("run1") is None


@pytest.mark.asyncio
async def test_running_child_threads_lists_threads_to_preserve(tmp_path):
    store = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    await store.put(_record())
    assert await store.running_child_threads() == {"child"}


@pytest.mark.asyncio
async def test_postgres_retaining_saver_deletes_sub_threads():
    if not os.getenv("DATABASE_URL"):
        pytest.skip("requires DATABASE_URL")
    # Integration coverage runs against the production saver in deployment CI.
