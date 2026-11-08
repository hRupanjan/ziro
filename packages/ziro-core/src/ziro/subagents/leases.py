"""Fenced ownership leases for durable child runs."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Protocol

from loguru import logger

from ziro.tools.procinfo import is_alive, proc_identity

LEASE_SECONDS = 30.0
RENEW_SECONDS = 10.0
FRESH_SECONDS = 25.0
LEASE_THREAD_NAME = "ziro-lease-keeper"  # the REPL routes this thread's log records to a file


@dataclass(frozen=True)
class OwnerId:
    host: str
    pid: int
    create_time: float | None
    nonce: str

    @classmethod
    def current(cls) -> OwnerId:
        identity = proc_identity(os.getpid())
        created = float(identity["create_time"]) if identity is not None else None
        return cls(socket.gethostname(), os.getpid(), created, uuid.uuid4().hex)

    def encode(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))

    @classmethod
    def decode(cls, value: str) -> OwnerId:
        return cls(**json.loads(value))


def owner_is_dead(owner: OwnerId) -> bool:
    """Only prove death for a same-host owner with a missing or reused PID."""
    if owner.host != socket.gethostname():
        return False
    return not is_alive(owner.pid, {"create_time": owner.create_time}, access_denied_alive=True)


class LeaseLost(Exception):
    """This process no longer owns the run it was driving: it stops, and writes nothing more."""


class LeaseStore(Protocol):
    def renew_lease(self, run_id: str, owner: str) -> bool: ...
    def try_take(self, run_id: str, owner: str, dead_owner: str | None = None) -> bool: ...


def _lease_clock() -> float:
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


class LeaseKeeper:
    """Renews held records from a dedicated thread and fences expired owners."""

    def __init__(self, store: LeaseStore, owner: OwnerId | None = None) -> None:
        self.store = store
        self.owner = owner or OwnerId.current()
        self.owner_key = self.owner.encode()
        self._held: dict[str, float] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=LEASE_THREAD_NAME, daemon=True)

    def start(self) -> None:
        if not self._thread.is_alive():
            self._thread.start()

    def hold(self, run_id: str) -> bool:
        sent_at = _lease_clock()
        ok = self.store.renew_lease(run_id, self.owner_key)
        if ok:
            with self._lock:
                self._held[run_id] = sent_at
            self.start()
        return ok

    def owns(self, run_id: str) -> bool:
        with self._lock:
            renewed = self._held.get(run_id)
        return renewed is not None and _lease_clock() - renewed < FRESH_SECONDS

    def try_take(self, run_id: str, previous_owner: OwnerId | None = None) -> bool:
        dead_key = previous_owner.encode() if previous_owner is not None and owner_is_dead(previous_owner) else None
        sent_at = _lease_clock()
        if not self.store.try_take(run_id, self.owner_key, dead_key):
            return False
        with self._lock:
            self._held[run_id] = sent_at
        self.start()
        return True

    def release(self, run_id: str) -> None:
        with self._lock:
            self._held.pop(run_id, None)

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1)

    def _run(self) -> None:
        while not self._stop.wait(RENEW_SECONDS):
            with self._lock:
                run_ids = list(self._held)
            for run_id in run_ids:
                sent_at = _lease_clock()
                try:
                    if self.store.renew_lease(run_id, self.owner_key):
                        with self._lock:
                            if run_id in self._held:
                                self._held[run_id] = sent_at
                    else:
                        with self._lock:
                            self._held.pop(run_id, None)
                except Exception as exc:  # noqa: BLE001 - failure expires ownership; never write to console
                    logger.opt(exception=exc).warning("lease renewal failed for {}", run_id)

    def __enter__(self) -> LeaseKeeper:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def keeper_for(store: LeaseStore) -> LeaseKeeper:
    """The process's one keeper for this store (one owner id, one renewal thread)."""
    keeper = getattr(store, "_keeper", None)
    if keeper is None:
        keeper = LeaseKeeper(store)
        setattr(store, "_keeper", keeper)
    return keeper
