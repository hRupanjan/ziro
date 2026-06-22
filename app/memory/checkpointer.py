import os
from contextlib import asynccontextmanager

from app.core.config import USE_PRODUCTION, DATABASE_URL


@asynccontextmanager
async def get_checkpointer():
    os.makedirs("./data", exist_ok=True)
    if USE_PRODUCTION:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async with AsyncPostgresSaver.from_conn_string(DATABASE_URL) as cp:
            await cp.setup()
            yield cp
    else:
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        async with AsyncSqliteSaver.from_conn_string("./data/checkpoints.db") as cp:
            yield cp
