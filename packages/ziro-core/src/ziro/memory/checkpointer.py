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

    from ziro.io.media_store import clear_thread, thread_dir
    from ziro.state.threads_index import fork_sources

    # a fork's copied messages still point at its ancestors' media (F44); compared by media
    # dir, since ids that sanitize alike ("a b", "a_b") share one
    if thread_dir(thread_id) not in {thread_dir(t) for t in fork_sources()}:
        clear_thread(thread_id)  # @ref / read_file media for this thread

    from ziro.llm.capabilities import reset_rejections

    reset_rejections(thread_id)

    from ziro.state.threads_index import delete_entry

    return delete_entry(thread_id)
