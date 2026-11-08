from __future__ import annotations

import socket

from ziro.subagents.leases import LeaseKeeper, OwnerId, owner_is_dead


class _Store:
    def __init__(self):
        self.owner = "old"
        self.taken = False

    def renew_lease(self, run_id: str, owner: str) -> bool:
        return self.owner == owner

    def try_take(self, run_id: str, owner: str, dead_owner: str | None = None) -> bool:
        self.taken = dead_owner == self.owner
        if self.taken:
            self.owner = owner
        return self.taken


def test_remote_owner_is_not_proven_dead():
    assert not owner_is_dead(OwnerId("some-other-host", -1, None, "n"))


def test_lease_keeper_only_owns_after_successful_renewal():
    store = _Store()
    keeper = LeaseKeeper(store, OwnerId(socket.gethostname(), 1, None, "local"))
    assert not keeper.owns("run")
    keeper.close()


def test_try_take_fences_dead_owner(monkeypatch):
    store = _Store()
    current = OwnerId(socket.gethostname(), 2, None, "current")
    previous = OwnerId(socket.gethostname(), 1, None, "previous")
    store.owner = previous.encode()
    monkeypatch.setattr("ziro.subagents.leases.owner_is_dead", lambda owner: True)
    keeper = LeaseKeeper(store, current)
    assert keeper.try_take("run", previous)
    assert store.owner == current.encode()
    keeper.close()


# ---- the lease against a real store (F45 6.2) ------------------------------------------------------------

import asyncio
import os
import time

import psutil
import pytest

from ziro.subagents import leases
from ziro.subagents.records import SqliteSpawnRecords


def _row(run_id: str = "run", owner: str = "", lease_until: float = 0.0) -> dict:
    return {"run_id": run_id, "root_thread": "root", "status": "running", "owner": owner, "lease_until": lease_until,
            "configurable": {}, "depth": 1}


def _me(nonce: str = "me", pid: int | None = None) -> OwnerId:
    return OwnerId(socket.gethostname(), os.getpid() if pid is None else pid, None, nonce)


async def test_lease_kept_while_blocking_prompt_open(tmp_path, monkeypatch):
    monkeypatch.setattr(leases, "RENEW_SECONDS", 0.05)
    store = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    keeper = LeaseKeeper(store, _me())
    await store.put(_row(owner=keeper.owner_key, lease_until=time.time() + 1))
    assert keeper.hold("run")
    before = (await store.get("run"))["lease_until"]
    time.sleep(0.4)  # the event loop is stuck, as in a blocking prompt: only the keeper's own thread can renew
    assert (await store.get("run"))["lease_until"] > before + 0.2 and keeper.owns("run")
    keeper.close()


def test_renewal_changing_zero_rows_does_not_count(monkeypatch):
    monkeypatch.setattr(leases, "RENEW_SECONDS", 0.05)
    store = _Store()
    keeper = LeaseKeeper(store, _me("a"))
    assert not keeper.hold("run") and not keeper.owns("run")  # the fenced UPDATE changed no row: not ours
    store.owner = keeper.owner_key
    assert keeper.hold("run") and keeper.owns("run")
    store.owner = "someone else"  # the lease was taken: the thread's next renewal changes nothing
    deadline = time.monotonic() + 5
    while keeper.owns("run") and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not keeper.owns("run")
    keeper.close()


async def test_taken_lease_rejects_writes(tmp_path):
    store = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    old, new = LeaseKeeper(store, _me("old")), LeaseKeeper(store, _me("new"))
    await store.put(_row(owner=old.owner_key, lease_until=time.time() - 1))  # expired
    assert new.try_take("run") and not old.hold("run")
    assert not await store.set_result("run", old.owner_key, "done", {"summary": "late"})  # the slow writer is fenced out
    assert await store.set_result("run", new.owner_key, "done", {"summary": "ok"})
    assert (await store.get("run"))["result"] == {"summary": "ok"}
    old.close(), new.close()


def test_owner_is_dead_never_signals(monkeypatch):
    def fail(*_a, **_k):
        raise AssertionError("os.kill must never be used to probe an owner")

    monkeypatch.setattr(os, "kill", fail)
    assert owner_is_dead(_me(pid=2**30))  # no such process
    assert not owner_is_dead(_me())  # this very process
    mine = psutil.Process(os.getpid()).create_time()
    assert owner_is_dead(OwnerId(socket.gethostname(), os.getpid(), mine + 100, "reused pid"))  # a different start time


def test_access_denied_counts_as_alive(monkeypatch):
    def denied(_pid):
        raise psutil.AccessDenied(_pid)

    def odd(_pid):
        raise RuntimeError("psutil oddity")

    for failure in (denied, odd):
        monkeypatch.setattr(psutil, "Process", failure)
        assert not owner_is_dead(_me())


async def test_same_host_dead_owner_taken_without_waiting(tmp_path):
    store = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    dead, alive, keeper = _me("dead", 2**30), _me("alive"), LeaseKeeper(store, _me("taker"))
    await store.put(_row("a", dead.encode(), time.time() + 1000))  # lease far from expiring
    await store.put(_row("b", alive.encode(), time.time() + 1000))
    assert keeper.try_take("a", dead)  # the owner is provably gone: no waiting out the lease
    assert not keeper.try_take("b", alive)  # a live owner keeps it until the lease expires
    keeper.close()


# ---- the root thread's lease replaces the marker's pid check (F45 6.2, 4.5) ---------------------------------

def _offer(tmp_path, monkeypatch, marker_pid: int, root_owner: OwnerId, lease_until: float):
    from types import SimpleNamespace

    from ziro.graph.approvals import ApprovalQueue, consume
    from ziro.graph.interrupts import InterruptResponse
    from ziro.runtime.turns import offer_cut_off
    from ziro.state import threads_index

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    records = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    mine = psutil.Process(os.getpid()).create_time()
    threads_index.open_turn("root", threads_index.TurnMarker("turn", marker_pid, mine if marker_pid == os.getpid() else 0.0))

    async def scenario():
        await records.put({**_row("root", root_owner.encode(), lease_until), "root_thread": "root"})
        graph = SimpleNamespace(checkpointer=SimpleNamespace(spawn_records=records),
                                aget_state=lambda _c: asyncio.sleep(0, SimpleNamespace(values={"messages": []})))
        queue = ApprovalQueue()
        asked: list[str] = []

        def render(req):
            asked.append(req.reason)
            return InterruptResponse(action="leave", source="human")

        consumer = asyncio.create_task(consume(queue, render))
        while queue.consumers == 0:
            await asyncio.sleep(0)
        outcome = await offer_cut_off(queue, graph, {"configurable": {"thread_id": "root"}}, None, "root")
        consumer.cancel()
        return outcome, asked

    return asyncio.run(scenario())


def test_only_the_lease_owner_offers_cut_off(tmp_path, monkeypatch):
    # the marker names a LIVE pid (this process), but the root lease belongs to a dead owner and has expired:
    # the lease decides, so the turn is offered
    outcome, asked = _offer(tmp_path, monkeypatch, os.getpid(), _me("gone", 2**30), time.time() - 1)
    assert outcome == "left" and len(asked) == 1


def test_a_live_lease_holder_is_never_offered_its_turn(tmp_path, monkeypatch):
    # the marker names a DEAD pid, but another live process holds an unexpired root lease: nothing is offered
    outcome, asked = _offer(tmp_path, monkeypatch, 2**30, _me("other-live"), time.time() + 1000)
    assert outcome == "none" and asked == []


def test_a_second_live_process_cannot_enter_a_turn_on_the_same_root(tmp_path, monkeypatch):
    from ziro.runtime.turns import IndexMarker, TurnBusy, TurnScope
    from ziro.graph.approvals import ApprovalQueue
    from ziro.state import threads_index

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    records = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    other = _me("other-live")  # a live process (this pid) with another owner id: not provably dead
    assert records.claim_root("root", other.encode(), {"data_dir": "d", "user_id": "u", "session_id": "root"})
    threads_index.open_turn("root", threads_index.TurnMarker("a-turn", os.getpid(), 0.0))

    async def enter():
        async with TurnScope(ApprovalQueue(), "root", marker=IndexMarker("root", records)):
            raise AssertionError("the turn must not run")

    with pytest.raises(TurnBusy):
        asyncio.run(enter())
    marker = threads_index.turn_marker("root")
    assert marker is not None and marker.turn_id == "a-turn"  # the owner's marker is untouched
    assert records.finish_root("root", other.encode())  # ... and so is its lease


def test_a_dead_owners_root_lease_is_taken_by_the_next_turn(tmp_path, monkeypatch):
    from ziro.runtime.turns import IndexMarker
    from ziro.state import threads_index

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    records = SqliteSpawnRecords(tmp_path / "checkpoints.db")
    dead = _me("dead", 2**30)  # its lease has not expired, but its process is gone
    assert records.claim_root("root", dead.encode(), {"data_dir": "d", "user_id": "u", "session_id": "root"})
    IndexMarker("root", records).open(threads_index.TurnMarker("new-turn", os.getpid(), 0.0))
    marker = threads_index.turn_marker("root")
    assert marker is not None and marker.turn_id == "new-turn"
    keeper = leases.keeper_for(records)
    assert keeper.owns("root")
    keeper.close()
