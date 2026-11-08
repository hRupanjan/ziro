"""Durable records for spawned subagent runs."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import time
from contextlib import asynccontextmanager
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from ziro.graph.approvals import LIVE_KEYS

_FIELDS = (
    "run_id data_dir user_id session_id root_thread parent_thread parent_ai_message_id "
    "parent_position task_index parent_agent_id agent_id task depth attempt model provider "
    "route effort response_format configurable ceiling_rights background continuation_step "
    "result status owner lease_until created_at"
).split()
_JSON_FIELDS = {"route", "effort", "response_format", "configurable", "ceiling_rights", "result"}
_TEXT = {"run_id", "data_dir", "user_id", "session_id", "root_thread", "parent_thread", "parent_ai_message_id",
         "parent_agent_id", "agent_id", "task", "model", "provider", "status", "owner"}
_PG_COLUMNS = ", ".join(
    f'"{n}" ' + ("JSONB" if n in _JSON_FIELDS else "DOUBLE PRECISION" if n in {"lease_until", "created_at"} else
                 "BIGINT" if n in {"parent_position", "task_index", "depth", "attempt", "continuation_step"} else
                 "BOOLEAN" if n == "background" else "TEXT") for n in _FIELDS)
LEASE = 30.0  # seconds a lease lasts past its last renewal (leases.LEASE_SECONDS)
_ROOT_FIELDS = ("run_id", "root_thread", "data_dir", "user_id", "session_id", "status", "owner",
                "lease_until", "created_at", "depth", "background", "continuation_step")
_SQLITE_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS spawn_record (" + ", ".join(
        f"{name} " + ("TEXT" if name in _JSON_FIELDS or name in _TEXT else
                      "REAL" if name in {"lease_until", "created_at"} else "INTEGER")
        for name in _FIELDS) + ", PRIMARY KEY(run_id))",
    "CREATE INDEX IF NOT EXISTS spawn_record_call ON spawn_record"
    "(parent_thread,parent_ai_message_id,parent_position,task_index)",
)


def _jsonable(value: object) -> object:
    """JSON for what a child's config carries beyond plain values (kind sets, a route's dataclasses)."""
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=str)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    raise TypeError(f"{type(value).__name__} is not stored in a spawn record")


def _jsonb(encoded: object):
    """A JSON column's parameter for psycopg, which will not adapt a bare dict or list."""
    from psycopg.types.json import Jsonb

    return Jsonb(json.loads(str(encoded)))


def _dumps(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), default=_jsonable)


def _encode(record: Mapping[str, object]) -> dict[str, object]:
    value = dict(record)
    configurable = value.get("configurable", {})
    if isinstance(configurable, Mapping):
        value["configurable"] = {k: v for k, v in configurable.items() if k not in LIVE_KEYS}
    value.setdefault("created_at", time.time())
    for key in _JSON_FIELDS:
        if value.get(key) is not None:
            value[key] = _dumps(value[key])
    return value


def _decode(row: tuple[object, ...]) -> dict[str, object]:
    result = dict(zip(_FIELDS, row, strict=True))
    for key in _JSON_FIELDS:
        if result[key] is not None:
            result[key] = json.loads(str(result[key])) if isinstance(result[key], (str, bytes)) else result[key]
    return result


class SpawnRecordStore(Protocol):
    async def put(self, record: Mapping[str, object]) -> None: ...
    async def get(self, run_id: str) -> dict[str, object] | None: ...
    async def find_by_call(self, parent_thread: str, parent_ai_message_id: str,
                           parent_position: int, task_index: int) -> dict[str, object] | None: ...
    async def set_result(self, run_id: str, owner: str, status: str, result: object) -> bool: ...
    async def running_for_root(self, root_thread: str, data_dir: str, user_id: str) -> list[dict[str, object]]: ...
    async def delete_root(self, root_thread: str, data_dir: str, user_id: str | None = None) -> None: ...
    async def running_child_threads(self) -> set[str]: ...
    async def set_continuation(self, run_id: str, owner: str, step: int) -> bool: ...
    async def set_background(self, run_id: str, owner: str, background: bool) -> bool: ...
    def claim_root(self, run_id: str, owner: str, root: Mapping[str, object]) -> bool: ...
    def finish_root(self, run_id: str, owner: str) -> bool: ...
    def owner_of(self, run_id: str) -> str | None: ...
    def renew_lease(self, run_id: str, owner: str) -> bool: ...
    def try_take(self, run_id: str, owner: str, dead_owner: str | None = None) -> bool: ...


class SqliteSpawnRecords:
    def __init__(self, path: Path) -> None:
        self.path = path

    @asynccontextmanager
    async def _connect(self):
        import aiosqlite

        async with aiosqlite.connect(self.path, timeout=30) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA busy_timeout=30000")
            for statement in _SQLITE_SCHEMA:
                await db.execute(statement)
            await db.commit()
            yield db

    def _sync(self):
        """A short-lived blocking connection for the lease thread and the turn marker."""
        import sqlite3

        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA busy_timeout=30000")
        for statement in _SQLITE_SCHEMA:
            db.execute(statement)
        return db

    async def put(self, record: Mapping[str, object]) -> None:
        value = _encode(record)
        async with self._connect() as db:
            await db.execute(f"INSERT OR REPLACE INTO spawn_record ({','.join(_FIELDS)}) VALUES ({','.join('?' for _ in _FIELDS)})",
                             [value.get(k) for k in _FIELDS])
            await db.commit()

    async def get(self, run_id: str) -> dict[str, object] | None:
        async with self._connect() as db:
            async with db.execute(f"SELECT {','.join(_FIELDS)} FROM spawn_record WHERE run_id=?", (run_id,)) as cur:
                row = await cur.fetchone()
        return _decode(row) if row else None

    async def find_by_call(self, parent_thread: str, parent_ai_message_id: str, parent_position: int,
                           task_index: int) -> dict[str, object] | None:
        async with self._connect() as db:
            async with db.execute(f"SELECT {','.join(_FIELDS)} FROM spawn_record WHERE parent_thread=? AND parent_ai_message_id=? AND parent_position=? AND task_index=? ORDER BY created_at LIMIT 1",
                                  (parent_thread, parent_ai_message_id, parent_position, task_index)) as cur:
                row = await cur.fetchone()
        return _decode(row) if row else None

    async def set_result(self, run_id: str, owner: str, status: str, result: object) -> bool:
        async with self._connect() as db:
            cur = await db.execute("UPDATE spawn_record SET status=?,result=? WHERE run_id=? AND owner=?",
                                   (status, _dumps(result), run_id, owner))
            await db.commit()
            return cur.rowcount == 1

    async def running_for_root(self, root_thread: str, data_dir: str, user_id: str) -> list[dict[str, object]]:
        async with self._connect() as db:
            async with db.execute(f"SELECT {','.join(_FIELDS)} FROM spawn_record WHERE root_thread=? AND data_dir=? AND user_id=? AND status='running' AND run_id<>root_thread",
                                  (root_thread, data_dir, user_id)) as cur:
                rows = await cur.fetchall()
        return [_decode(row) for row in rows]

    async def delete_root(self, root_thread: str, data_dir: str, user_id: str | None = None) -> None:
        async with self._connect() as db:
            await db.execute("DELETE FROM spawn_record WHERE root_thread=? AND data_dir=? AND (? IS NULL OR user_id=?)",
                             (root_thread, data_dir, user_id, user_id))
            await db.commit()

    async def running_child_threads(self) -> set[str]:
        async with self._connect() as db:
            async with db.execute("SELECT configurable FROM spawn_record WHERE status='running'") as cur:
                rows = await cur.fetchall()
        return {str(value["thread_id"]) for (raw,) in rows
                if isinstance(raw, str) and (value := json.loads(raw)).get("thread_id")}

    async def set_continuation(self, run_id: str, owner: str, step: int) -> bool:
        async with self._connect() as db:
            cur = await db.execute("UPDATE spawn_record SET continuation_step=? WHERE run_id=? AND owner=?",
                                   (step, run_id, owner))
            await db.commit()
            return cur.rowcount == 1

    async def set_background(self, run_id: str, owner: str, background: bool) -> bool:
        async with self._connect() as db:
            cur = await db.execute("UPDATE spawn_record SET background=? WHERE run_id=? AND owner=?",
                                   (int(background), run_id, owner))
            await db.commit()
            return cur.rowcount == 1

    def owner_of(self, run_id: str) -> str | None:
        with contextlib.closing(self._sync()) as db:
            row = db.execute("SELECT owner FROM spawn_record WHERE run_id=?", (run_id,)).fetchone()
        return row[0] if row else None

    def renew_lease(self, run_id: str, owner: str) -> bool:
        with contextlib.closing(self._sync()) as db:
            cur = db.execute("UPDATE spawn_record SET lease_until=? WHERE run_id=? AND owner=?",
                             (time.time() + LEASE, run_id, owner))
            db.commit()
            return cur.rowcount == 1

    def try_take(self, run_id: str, owner: str, dead_owner: str | None = None) -> bool:
        with contextlib.closing(self._sync()) as db:
            now = time.time()
            cur = db.execute("UPDATE spawn_record SET owner=?,lease_until=? WHERE run_id=? AND (lease_until < ? OR owner=?)",
                             (owner, now + LEASE, run_id, now, dead_owner))
            db.commit()
            return cur.rowcount == 1

    def claim_root(self, run_id: str, owner: str, root: Mapping[str, object]) -> bool:
        """Lease the root thread for an open turn: new, ours already, finished, or expired."""
        now = time.time()
        row = {"run_id": run_id, "root_thread": run_id, "status": "running", "owner": owner, "lease_until": now + LEASE,
               "created_at": now, "depth": 0, "background": 0, "continuation_step": 0, **root}
        with contextlib.closing(self._sync()) as db:
            cur = db.execute(
                f"INSERT INTO spawn_record ({','.join(_ROOT_FIELDS)}) VALUES ({','.join('?' for _ in _ROOT_FIELDS)}) "
                "ON CONFLICT(run_id) DO UPDATE SET status='running', owner=excluded.owner, lease_until=excluded.lease_until "
                "WHERE spawn_record.owner=excluded.owner OR spawn_record.lease_until < ? OR spawn_record.status<>'running'",
                [*(row.get(k) for k in _ROOT_FIELDS), now])
            db.commit()
            return cur.rowcount == 1

    def finish_root(self, run_id: str, owner: str) -> bool:
        with contextlib.closing(self._sync()) as db:
            cur = db.execute("UPDATE spawn_record SET status='done' WHERE run_id=? AND owner=?", (run_id, owner))
            db.commit()
            return cur.rowcount == 1


class PostgresSpawnRecords:
    """Postgres implementation; setup creates the phase-2 migration table."""

    def __init__(self, connection_string: str) -> None:
        self.connection_string = connection_string

    async def setup(self) -> None:
        async with await self._connect():
            pass

    async def _connect(self):
        import psycopg

        db = await psycopg.AsyncConnection.connect(self.connection_string)
        await db.execute(f"CREATE TABLE IF NOT EXISTS spawn_record ({_PG_COLUMNS}, PRIMARY KEY(run_id))")
        await db.execute("CREATE INDEX IF NOT EXISTS spawn_record_call ON spawn_record(parent_thread,parent_ai_message_id,parent_position,task_index)")
        await db.commit()
        return db

    async def put(self, record: Mapping[str, object]) -> None:
        value = _encode(record)
        async with await self._connect() as db:
            names = ",".join(_FIELDS)
            vals = [_jsonb(value[k]) if k in _JSON_FIELDS and value.get(k) is not None else value.get(k) for k in _FIELDS]
            await db.execute(f"INSERT INTO spawn_record ({names}) VALUES ({','.join('%s' for _ in _FIELDS)}) ON CONFLICT(run_id) DO UPDATE SET " + ",".join(f"{k}=EXCLUDED.{k}" for k in _FIELDS[1:]), vals)
            await db.commit()

    async def _query(self, query: str, params: tuple[object, ...]) -> list[dict[str, object]]:
        async with await self._connect() as db:
            async with db.cursor() as cur:
                await cur.execute(query, params)
                rows = await cur.fetchall()
        return [_decode(row) for row in rows]

    async def get(self, run_id: str) -> dict[str, object] | None:
        rows = await self._query(f"SELECT {','.join(_FIELDS)} FROM spawn_record WHERE run_id=%s", (run_id,))
        return rows[0] if rows else None

    async def find_by_call(self, parent_thread: str, parent_ai_message_id: str, parent_position: int, task_index: int) -> dict[str, object] | None:
        rows = await self._query(f"SELECT {','.join(_FIELDS)} FROM spawn_record WHERE parent_thread=%s AND parent_ai_message_id=%s AND parent_position=%s AND task_index=%s ORDER BY created_at LIMIT 1", (parent_thread, parent_ai_message_id, parent_position, task_index))
        return rows[0] if rows else None

    async def set_result(self, run_id: str, owner: str, status: str, result: object) -> bool:
        async with await self._connect() as db:
            cur = await db.execute("UPDATE spawn_record SET status=%s,result=%s WHERE run_id=%s AND owner=%s", (status, _jsonb(_dumps(result)), run_id, owner))
            await db.commit()
            return cur.rowcount == 1

    async def running_for_root(self, root_thread: str, data_dir: str, user_id: str) -> list[dict[str, object]]:
        return await self._query(f"SELECT {','.join(_FIELDS)} FROM spawn_record WHERE root_thread=%s AND data_dir=%s AND user_id=%s AND status='running' AND run_id<>root_thread", (root_thread, data_dir, user_id))

    async def delete_root(self, root_thread: str, data_dir: str, user_id: str | None = None) -> None:
        async with await self._connect() as db:
            await db.execute("DELETE FROM spawn_record WHERE root_thread=%s AND data_dir=%s AND (%s::text IS NULL OR user_id=%s)",
                             (root_thread, data_dir, user_id, user_id))
            await db.commit()

    async def running_child_threads(self) -> set[str]:
        async with await self._connect() as db:
            async with db.cursor() as cur:
                await cur.execute("SELECT configurable FROM spawn_record WHERE status='running'")
                rows = await cur.fetchall()
        return {str(value["thread_id"]) for (raw,) in rows
                if isinstance((value := raw), dict) and value.get("thread_id")}

    async def set_continuation(self, run_id: str, owner: str, step: int) -> bool:
        async with await self._connect() as db:
            cur = await db.execute("UPDATE spawn_record SET continuation_step=%s WHERE run_id=%s AND owner=%s", (step, run_id, owner))
            await db.commit()
            return cur.rowcount == 1

    async def set_background(self, run_id: str, owner: str, background: bool) -> bool:
        async with await self._connect() as db:
            cur = await db.execute("UPDATE spawn_record SET background=%s WHERE run_id=%s AND owner=%s", (background, run_id, owner))
            await db.commit()
            return cur.rowcount == 1

    def owner_of(self, run_id: str) -> str | None:
        import psycopg

        with psycopg.connect(self.connection_string) as db:
            row = db.execute("SELECT owner FROM spawn_record WHERE run_id=%s", (run_id,)).fetchone()
        return row[0] if row else None

    def renew_lease(self, run_id: str, owner: str) -> bool:
        import psycopg

        with psycopg.connect(self.connection_string) as db:
            cur = db.execute("UPDATE spawn_record SET lease_until=extract(epoch from now()) + 30 WHERE run_id=%s AND owner=%s", (run_id, owner))
            return cur.rowcount == 1

    def try_take(self, run_id: str, owner: str, dead_owner: str | None = None) -> bool:
        import psycopg

        with psycopg.connect(self.connection_string) as db:
            cur = db.execute("UPDATE spawn_record SET owner=%s,lease_until=extract(epoch from now()) + 30 WHERE run_id=%s AND (lease_until < extract(epoch from now()) OR owner=%s)", (owner, run_id, dead_owner))
            return cur.rowcount == 1

    def claim_root(self, run_id: str, owner: str, root: Mapping[str, object]) -> bool:
        import psycopg

        row = {"run_id": run_id, "root_thread": run_id, "status": "running", "owner": owner,
               "created_at": time.time(), "depth": 0, "background": False, "continuation_step": 0, **root}
        columns = [k for k in _ROOT_FIELDS if k != "lease_until"]
        with psycopg.connect(self.connection_string) as db:
            db.execute(f"CREATE TABLE IF NOT EXISTS spawn_record ({_PG_COLUMNS}, PRIMARY KEY(run_id))")
            cur = db.execute(
                f"INSERT INTO spawn_record ({','.join(columns)},lease_until) VALUES ({','.join('%s' for _ in columns)}, extract(epoch from now()) + 30) "
                "ON CONFLICT(run_id) DO UPDATE SET status='running', owner=excluded.owner, lease_until=excluded.lease_until "
                "WHERE spawn_record.owner=excluded.owner OR spawn_record.lease_until < extract(epoch from now()) OR spawn_record.status<>'running'",
                [row.get(k) for k in columns])
            return cur.rowcount == 1

    def finish_root(self, run_id: str, owner: str) -> bool:
        import psycopg

        with psycopg.connect(self.connection_string) as db:
            cur = db.execute("UPDATE spawn_record SET status='done' WHERE run_id=%s AND owner=%s", (run_id, owner))
            return cur.rowcount == 1
