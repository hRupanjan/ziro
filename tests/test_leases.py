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
