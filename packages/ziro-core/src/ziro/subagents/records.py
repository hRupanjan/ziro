"""Durable records for spawned subagent runs."""

from __future__ import annotations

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


def _encode(record: Mapping[str, object]) -> dict[str, object]:
    value = dict(record)
    configurable = value.get("configurable", {})
    if isinstance(configurable, Mapping):
        value["configurable"] = {k: v for k, v in configurable.items() if k not in LIVE_KEYS}
    value.setdefault("created_at", time.time())
    for key in _JSON_FIELDS:
        if value.get(key) is not None:
            value[key] = json.dumps(value[key], separators=(",", ":"))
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
    async def delete_root(self, root_thread: str) -> None: ...
    async def running_child_threads(self) -> set[str]: ...


class SqliteSpawnRecords:
    def __init__(self, path: Path) -> None:
        self.path = path

    @asynccontextmanager
    async def _connect(self):
        import aiosqlite

        async with aiosqlite.connect(self.path, timeout=30) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA busy_timeout=30000")
            await db.execute("CREATE TABLE IF NOT EXISTS spawn_record (" + ", ".join(
                f"{name} {'TEXT' if name in _JSON_FIELDS or name in {'run_id','data_dir','user_id','session_id','root_thread','parent_thread','parent_ai_message_id','parent_agent_id','agent_id','task','model','provider','status','owner'} else 'REAL' if name in {'lease_until','created_at'} else 'INTEGER'}"
                for name in _FIELDS
            ) + ", PRIMARY KEY(run_id))")
            await db.execute("CREATE INDEX IF NOT EXISTS spawn_record_call ON spawn_record(parent_thread,parent_ai_message_id,parent_position,task_index)")
            await db.commit()
            yield db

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
                                   (status, json.dumps(result), run_id, owner))
            await db.commit()
            return cur.rowcount == 1

    async def running_for_root(self, root_thread: str, data_dir: str, user_id: str) -> list[dict[str, object]]:
        async with self._connect() as db:
            async with db.execute(f"SELECT {','.join(_FIELDS)} FROM spawn_record WHERE root_thread=? AND data_dir=? AND user_id=? AND status='running'",
                                  (root_thread, data_dir, user_id)) as cur:
                rows = await cur.fetchall()
        return [_decode(row) for row in rows]

    async def delete_root(self, root_thread: str) -> None:
        async with self._connect() as db:
            await db.execute("DELETE FROM spawn_record WHERE root_thread=?", (root_thread,))
            await db.commit()

    async def running_child_threads(self) -> set[str]:
        async with self._connect() as db:
            async with db.execute("SELECT configurable FROM spawn_record WHERE status='running'") as cur:
                rows = await cur.fetchall()
        return {str(value["thread_id"]) for (raw,) in rows
                if isinstance(raw, str) and (value := json.loads(raw)).get("thread_id")}

    def renew_lease(self, run_id: str, owner: str) -> bool:
        import sqlite3

        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("PRAGMA busy_timeout=30000")
            cur = db.execute("UPDATE spawn_record SET lease_until=? WHERE run_id=? AND owner=?",
                             (time.time() + 30, run_id, owner))
            return cur.rowcount == 1

    def try_take(self, run_id: str, owner: str, dead_owner: str | None = None) -> bool:
        import sqlite3

        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("PRAGMA busy_timeout=30000")
            now = time.time()
            cur = db.execute("UPDATE spawn_record SET owner=?,lease_until=? WHERE run_id=? AND (lease_until < ? OR owner=?)",
                             (owner, now + 30, run_id, now, dead_owner))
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
        columns = ", ".join(f'"{n}" ' + ("JSONB" if n in _JSON_FIELDS else "DOUBLE PRECISION" if n in {"lease_until", "created_at"} else "BIGINT" if n in {"parent_position", "task_index", "depth", "attempt", "continuation_step"} else "TEXT") for n in _FIELDS)
        await db.execute(f"CREATE TABLE IF NOT EXISTS spawn_record ({columns}, PRIMARY KEY(run_id))")
        await db.execute("CREATE INDEX IF NOT EXISTS spawn_record_call ON spawn_record(parent_thread,parent_ai_message_id,parent_position,task_index)")
        await db.commit()
        return db

    async def put(self, record: Mapping[str, object]) -> None:
        value = _encode(record)
        async with await self._connect() as db:
            names = ",".join(_FIELDS)
            vals = [json.loads(str(value[k])) if k in _JSON_FIELDS and value.get(k) is not None else value.get(k) for k in _FIELDS]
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
            cur = await db.execute("UPDATE spawn_record SET status=%s,result=%s WHERE run_id=%s AND owner=%s", (status, json.dumps(result), run_id, owner))
            await db.commit()
            return cur.rowcount == 1

    async def running_for_root(self, root_thread: str, data_dir: str, user_id: str) -> list[dict[str, object]]:
        return await self._query(f"SELECT {','.join(_FIELDS)} FROM spawn_record WHERE root_thread=%s AND data_dir=%s AND user_id=%s AND status='running'", (root_thread, data_dir, user_id))

    async def delete_root(self, root_thread: str) -> None:
        async with await self._connect() as db:
            await db.execute("DELETE FROM spawn_record WHERE root_thread=%s", (root_thread,))
            await db.commit()

    async def running_child_threads(self) -> set[str]:
        async with await self._connect() as db:
            async with db.cursor() as cur:
                await cur.execute("SELECT configurable FROM spawn_record WHERE status='running'")
                rows = await cur.fetchall()
        return {str(value["thread_id"]) for (raw,) in rows
                if isinstance((value := raw), dict) and value.get("thread_id")}

    def renew_lease(self, run_id: str, owner: str) -> bool:
        import psycopg

        with psycopg.connect(self.connection_string) as db:
            cur = db.execute("UPDATE spawn_record SET lease_until=now() + interval '30 seconds' WHERE run_id=%s AND owner=%s", (run_id, owner))
            return cur.rowcount == 1

    def try_take(self, run_id: str, owner: str, dead_owner: str | None = None) -> bool:
        import psycopg

        with psycopg.connect(self.connection_string) as db:
            cur = db.execute("UPDATE spawn_record SET owner=%s,lease_until=now() + interval '30 seconds' WHERE run_id=%s AND (lease_until < now() OR owner=%s)", (owner, run_id, dead_owner))
            return cur.rowcount == 1
