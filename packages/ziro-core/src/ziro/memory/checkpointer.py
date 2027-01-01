import functools
import json
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from loguru import logger

from ziro.core import config
from ziro.core.paths import data_identity, resolve_workspace_data_dir

SWEPT = 1  # ``PRAGMA user_version`` once a DB had its one-time retention sweep (#241)


@asynccontextmanager
async def get_checkpointer():
    # Checkpoints (thread state) are per-project — they live with the workspace.
    data_dir = resolve_workspace_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    if config.use_production():
        from ziro.subagents.records import PostgresSpawnRecords

        async with _postgres_saver_class().from_conn_string(config.get_database_url()) as cp:
            await cp.setup()
            cp.spawn_records = PostgresSpawnRecords(config.get_database_url())
            await cp.spawn_records.setup()
            yield cp
    else:
        from ziro.state.chat_copy import log_notice_once
        from ziro.subagents.records import SqliteSpawnRecords

        log_notice_once()

        async with RetainingSqliteSaver.from_conn_string(str(data_dir / "checkpoints.db")) as cp:
            await cp.maintain(data_dir)
            cp.spawn_records = SqliteSpawnRecords(data_dir / "checkpoints.db")
            yield cp


def _source(metadata: bytes | None) -> str | None:
    try:
        return json.loads(metadata or b"{}").get("source")
    except ValueError:
        return None


async def _running_children(saver: object, thread_id: str) -> set[str]:
    """The ``running`` child threads a delete of ``thread_id`` must keep: none when it is a root thread
    (deleting the root deletes its records first, and everything under it goes)."""
    records = getattr(saver, "spawn_records", None)
    if records is None:
        return set()
    if "::sub::" not in thread_id:
        from ziro.state.threads_index import load_index

        user = (load_index().get(thread_id) or {}).get("user")  # the records of this workspace and user only
        await records.delete_root(thread_id, data_identity(), user if isinstance(user, str) else None)
        return set()
    return await records.running_child_threads()


# With data.location: project the DB lives in the project folder, so a cloned repo can ship one (home,
# the default, keeps it in ~/.ziro/projects; this still guards a DB copied from the folder). The default
# serializer calls any function a row names; this one builds LangGraph's own safe types and the
# sentinels tools return.
_SERDE = JsonPlusSerializer(allowed_msgpack_modules=[
    ("ziro.tasks.reducer", "ReplaceTodos"), ("ziro.graph.state", "ReplaceActiveTools"),
    ("ziro.graph.state", "_ReplaceRuns"), ("ziro.graph.interrupts", "InterruptKind")])


class RetainingSqliteSaver(AsyncSqliteSaver):
    """The SQLite saver, minus the checkpoints nothing reads (#241).

    LangGraph writes the whole message list at every step of a turn. Resume reads the newest
    checkpoint, a fork reads settled turn ends, so a turn's intermediate checkpoints (a row with a
    ``loop`` child, and the turn's ``input`` row) go once the next turn starts. A thread's
    subagent children (``<id>::sub::...``) go with it. The format is unchanged, so an older ziro
    still reads the DB."""

    serde = _SERDE

    async def aput(self, config, checkpoint, metadata, new_versions):
        saved = await super().aput(config, checkpoint, metadata, new_versions)
        conf = config["configurable"]
        if metadata.get("source") == "input" and conf.get("checkpoint_id") and not conf.get("checkpoint_ns"):
            try:  # the previous turn is over: keep its end (this input's parent), drop the steps before it
                await self._prune_turn(str(conf["thread_id"]), conf["checkpoint_id"])
            except Exception as exc:  # noqa: BLE001 — a kept row is a leak, never a failed turn
                logger.debug("checkpoint retention skipped for {}: {}", conf["thread_id"], exc)
        return saved

    async def _prune_turn(self, thread_id: str, end: str) -> None:
        doomed: list[str] = []
        async with self.lock:
            cur_source, parent = await self._row(thread_id, end)
            # walk back from the end through the turn's steps; its ``input`` row is the last to go
            while cur_source in ("loop", "update") and parent:
                cur_source, grand = await self._row(thread_id, parent)
                if cur_source not in ("loop", "input"):
                    break
                doomed.append(parent)
                parent = grand
            await self._delete(thread_id, doomed)
        await self._reclaim()

    async def _row(self, thread_id: str, checkpoint_id: str) -> tuple[str | None, str | None]:
        async with self.conn.execute(
            "SELECT metadata, parent_checkpoint_id FROM checkpoints "
            "WHERE thread_id = ? AND checkpoint_ns = '' AND checkpoint_id = ?", (thread_id, checkpoint_id),
        ) as cur:
            row = await cur.fetchone()
        return (_source(row[0]), row[1]) if row else (None, None)

    async def _delete(self, thread_id: str, ids: list[str]) -> None:
        """Delete ``ids`` of ``thread_id`` and their writes; the caller holds ``self.lock``."""
        if not ids:
            return
        for table in ("checkpoints", "writes"):
            await self.conn.executemany(
                f"DELETE FROM {table} WHERE thread_id = ? AND checkpoint_ns = '' AND checkpoint_id = ?",
                [(thread_id, i) for i in ids])
        await self.conn.commit()

    async def _reclaim(self) -> None:
        """Hand freed pages back to the disk; a no-op unless the DB has ``auto_vacuum=INCREMENTAL``."""
        # a cursor steps the pragma once, freeing one page; a script runs it to the end
        async with self.conn.executescript("PRAGMA incremental_vacuum;"):
            pass

    async def adelete_thread(self, thread_id: str) -> None:
        running = await _running_children(self, thread_id)
        if thread_id in running:  # a running child's checkpoints are its recovery (6.5)
            return
        await super().adelete_thread(thread_id)
        prefix = f"{thread_id}::sub::"
        bounds = (prefix, prefix[:-1] + ";")  # every id starting with the prefix (";" follows ":")
        keep = ", ".join("?" for _ in running)
        async with self.lock:
            for table in ("checkpoints", "writes"):
                await self.conn.execute(
                    f"DELETE FROM {table} WHERE thread_id >= ? AND thread_id < ?"
                    + (f" AND thread_id NOT IN ({keep})" if running else ""), (*bounds, *running))
            await self.conn.commit()
        await self._reclaim()

    async def maintain(self, data_dir: Path) -> None:
        """A new DB gets incremental auto-vacuum; an older one is swept once, then VACUUMed once
        (which turns auto-vacuum on). Best-effort: a failure leaves the DB as it was."""
        try:
            async with self.conn.execute("SELECT count(*) FROM sqlite_master WHERE name = 'checkpoints'") as cur:
                fresh = await cur.fetchone() == (0,)
            if fresh:  # must precede the first table
                await self.conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
                await self.conn.execute(f"PRAGMA user_version = {SWEPT}")
                return
            if await self._pragma("user_version") < SWEPT:
                await self._sweep()
                await self.conn.execute(f"PRAGMA user_version = {SWEPT}")
            if await self._pragma("auto_vacuum") == 0:
                live = (await self._pragma("page_count") - await self._pragma("freelist_count")) * \
                    await self._pragma("page_size")
                if shutil.disk_usage(data_dir).free < 2 * live:  # VACUUM copies the DB; retried next launch
                    return
                await self.conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
                await self.conn.execute("VACUUM")  # fails while another process writes; retried next launch
                await self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception as exc:  # noqa: BLE001
            logger.debug("checkpoint maintenance skipped: {}", exc)

    async def _pragma(self, name: str) -> int:
        async with self.conn.execute(f"PRAGMA {name}") as cur:
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def _sweep(self) -> None:
        """Apply turn retention to every thread, and drop subagent children whose parent is gone."""
        running_children: set[str] = set()
        async with self.conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='spawn_record'"
        ) as cur:
            has_records = await cur.fetchone() != (0,)
        if has_records:
            async with self.conn.execute(
                "SELECT configurable FROM spawn_record WHERE status='running'"
            ) as cur:
                for (raw,) in await cur.fetchall():
                    try:
                        thread_id = json.loads(raw or "{}").get("thread_id")
                        if isinstance(thread_id, str):
                            running_children.add(thread_id)
                    except (TypeError, ValueError):
                        continue
        rows: dict[str, dict[str, tuple[str | None, str | None]]] = {}
        async with self.conn.execute(
            "SELECT thread_id, checkpoint_id, parent_checkpoint_id, metadata FROM checkpoints "
            "WHERE checkpoint_ns = ''") as cur:
            async for tid, cid, parent, meta in cur:
                rows.setdefault(tid, {})[cid] = (_source(meta), parent)
        async with self.lock:
            for tid, by_id in rows.items():
                doomed = [p for src, p in by_id.values()
                          if src in ("loop", "update") and p in by_id and by_id[p][0] in ("loop", "input")]
                for i in range(0, len(doomed), 500):  # short transactions: another process may be writing
                    await self._delete(tid, doomed[i:i + 500])
            async with self.conn.execute("SELECT DISTINCT thread_id FROM checkpoints") as cur:
                saved = {r[0] for r in await cur.fetchall()}
            for tid in saved:
                if tid not in running_children and "::sub::" in tid and tid.split("::sub::", 1)[0] not in saved:
                    for table in ("checkpoints", "writes"):
                        await self.conn.execute(f"DELETE FROM {table} WHERE thread_id = ?", (tid,))
                    await self.conn.commit()


@functools.cache
def _postgres_saver_class():
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    class RetainingPostgresSaver(AsyncPostgresSaver):
        """Postgres saver that also removes namespaced child checkpoints (a saver, so ``build_graph`` takes it)."""

        async def adelete_thread(self, thread_id: str) -> None:
            running = await _running_children(self, thread_id)
            if thread_id in running:
                return
            await super().adelete_thread(thread_id)
            keep = list(running)
            async with self._cursor(pipeline=True) as cur:
                for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
                    # starts_with is a literal prefix: "_" and "%" in a thread id are not wildcards
                    await cur.execute(
                        f"DELETE FROM {table} WHERE starts_with(thread_id, %s) AND NOT (thread_id = ANY(%s))",
                        (f"{thread_id}::sub::", keep))

    return RetainingPostgresSaver


async def purge_thread(thread_id: str) -> None:
    """Delete a thread's checkpointed conversation (no live engine — e.g. the
    launch-time picker). Opens ``get_checkpointer()`` briefly. Best-effort:
    swallows every error (a missing/already-gone thread is a no-op), never
    raises."""
    try:
        async with get_checkpointer() as cp:
            await cp.adelete_thread(thread_id)
    except Exception:  # noqa: BLE001 — best-effort purge, never fatal
        pass


async def delete_thread(thread_id: str, *, checkpointer=None, store=None) -> bool:
    """Purge the checkpoint (via ``checkpointer`` if already open, else a
    fresh ``purge_thread``) then drop the ``threads.json`` entry. Returns
    whether the index entry existed. Never raises — deletion is permanent and
    best-effort on both halves. ``store`` also drops the thread's subagent
    transcripts once no fork can read them."""
    try:
        if checkpointer is not None:
            await checkpointer.adelete_thread(thread_id)
        else:
            await purge_thread(thread_id)
    except Exception:  # noqa: BLE001 — best-effort purge, never fatal
        pass

    from ziro.io.media_store import clear_thread
    from ziro.state.threads_index import delete_entry, fork_ancestors, fork_sources, load_index

    lineage = fork_ancestors(thread_id)  # read before the entry goes
    # the entry goes BEFORE the forks are read: a fork then either landed first and is seen below, or finds
    # the entry gone and is refused (#234)
    existed = delete_entry(thread_id)
    if store is not None:
        from ziro.permissions.store import clear_session_grants

        try:
            clear_session_grants(store, thread_id)
        except Exception:  # noqa: BLE001 - deletion remains best-effort
            pass
    # a fork's copied messages still point at its ancestors' media (F44)
    sources = fork_sources()
    if thread_id not in sources:
        # @ref / read_file media for this thread; other known ids guard the shared pre-#219 dirs
        clear_thread(thread_id, (sources | set(load_index())) - {thread_id})
        _clear_transcripts(store, thread_id)
        from ziro.graph.journal import clear_thread as clear_journal

        clear_journal(store, thread_id)

    from ziro.llm.capabilities import reset_rejections

    reset_rejections(thread_id)

    # a deleted ancestor's media waited for its last fork; free it once nothing points at it
    sources, known = fork_sources(), set(load_index())
    for anc in lineage:
        if anc not in known and anc not in sources and not await _still_saved(anc, checkpointer):
            clear_thread(anc, (sources | known) - {anc})
            _clear_transcripts(store, anc)
    return existed


def _clear_transcripts(store, thread_id: str) -> None:
    """Drop ``thread_id``'s subagent transcripts and its children's nested ones, written in this
    workspace. Best-effort: a transcript left behind is a leak, never a failed delete."""
    if store is None:
        return
    try:
        # the store is per user: another project's thread of the same id (``--thread main``) shares the
        # namespace, and an untagged pre-#223 run may be its; keep both
        mine = {"data_dir": data_identity()}
        owners: list[tuple[str, ...]] = []
        while page := store.list_namespaces(prefix=("subagent_runs",), max_depth=2, limit=100, offset=len(owners)):
            owners += page
        for ns in owners:
            if len(ns) == 2 and (ns[1] == thread_id or ns[1].startswith(f"{thread_id}::sub::")):
                while items := store.search(ns, filter=mine, limit=100):
                    for item in items:
                        store.delete(ns, item.key)
    except Exception:  # noqa: BLE001
        pass


async def _still_saved(thread_id: str, checkpointer=None) -> bool:
    """Whether ``thread_id`` still has a checkpoint (an unindexed but live thread). True
    on any error: a leaked media dir is better than a deleted one still in use."""
    from ziro.state.snapshot import thread_config

    try:
        if checkpointer is not None:
            return await checkpointer.aget_tuple(thread_config(thread_id)) is not None
        async with get_checkpointer() as cp:
            return await cp.aget_tuple(thread_config(thread_id)) is not None
    except Exception:  # noqa: BLE001
        return True
