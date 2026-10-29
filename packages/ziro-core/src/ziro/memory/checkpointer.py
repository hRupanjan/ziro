from contextlib import asynccontextmanager

from ziro.core import config
from ziro.core.paths import resolve_workspace_data_dir


@asynccontextmanager
async def get_checkpointer():
    # Checkpoints (thread state) are per-project — they live with the workspace.
    data_dir = resolve_workspace_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    if config.use_production():
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async with AsyncPostgresSaver.from_conn_string(config.get_database_url()) as cp:
            await cp.setup()
            yield cp
    else:
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        async with AsyncSqliteSaver.from_conn_string(str(data_dir / "checkpoints.db")) as cp:
            yield cp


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


async def delete_thread(thread_id: str, *, checkpointer=None) -> bool:
    """Purge the checkpoint (via ``checkpointer`` if already open, else a
    fresh ``purge_thread``) then drop the ``threads.json`` entry. Returns
    whether the index entry existed. Never raises — deletion is permanent and
    best-effort on both halves."""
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
    # a fork's copied messages still point at its ancestors' media (F44)
    sources = fork_sources()
    if thread_id not in sources:
        # @ref / read_file media for this thread; other known ids guard the shared pre-#219 dirs
        clear_thread(thread_id, (sources | set(load_index())) - {thread_id})

    from ziro.llm.capabilities import reset_rejections

    reset_rejections(thread_id)

    existed = delete_entry(thread_id)
    # a deleted ancestor's media waited for its last fork; free it once nothing points at it
    sources, known = fork_sources(), set(load_index())
    for anc in lineage:
        if anc not in known and anc not in sources and not await _still_saved(anc, checkpointer):
            clear_thread(anc, (sources | known) - {anc})
    return existed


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
