from contextlib import asynccontextmanager

from app.core.config import USE_PRODUCTION, DATABASE_URL
from app.core.paths import resolve_workspace_data_dir


@asynccontextmanager
async def get_checkpointer():
    # Checkpoints (thread state) are per-project — they live with the workspace.
    data_dir = resolve_workspace_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    if USE_PRODUCTION:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async with AsyncPostgresSaver.from_conn_string(DATABASE_URL) as cp:
            await cp.setup()
            yield cp
    else:
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        async with AsyncSqliteSaver.from_conn_string(str(data_dir / "checkpoints.db")) as cp:
            yield cp
