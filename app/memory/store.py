import os
import uuid
from contextlib import contextmanager

from app.core.config import USE_PRODUCTION, DATABASE_URL


@contextmanager
def get_store():
    if USE_PRODUCTION:
        from langgraph.store.postgres import PostgresStore

        with PostgresStore.from_conn_string(DATABASE_URL) as store:
            store.setup()
            yield store
    else:
        from langgraph.store.sqlite import SqliteStore

        os.makedirs("./data", exist_ok=True)
        with SqliteStore.from_conn_string("./data/memories.db") as store:
            store.setup()
            yield store


def save_memory(store, user_id: str, content: str, agent_id: str = "default") -> None:
    store.put(("memory", user_id, agent_id), str(uuid.uuid4()), {"content": content})


def load_memories(store, user_id: str, agent_id: str = "default") -> list[str]:
    items = store.search(("memory", user_id, agent_id))
    return [item.value["content"] for item in items]
