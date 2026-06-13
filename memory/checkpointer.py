import os
from contextlib import contextmanager

from config import USE_PRODUCTION, DATABASE_URL


@contextmanager
def get_checkpointer():
    os.makedirs("./data", exist_ok=True)
    if USE_PRODUCTION:
        from langgraph.checkpoint.postgres import PostgresSaver

        with PostgresSaver.from_conn_string(DATABASE_URL) as cp:
            cp.setup()
            yield cp
    else:
        from langgraph.checkpoint.sqlite import SqliteSaver

        with SqliteSaver.from_conn_string("./data/checkpoints.db") as cp:
            yield cp
