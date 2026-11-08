"""Durable allow-always grants — per user + agent.

Mirrors ``ziro/memory/store.py`` exactly: a ``("permissions", user_id, agent_id)``
namespace that works on ``SqliteStore`` (dev) and ``PostgresStore`` (prod) with no
code difference. The store entry is keyed on the ``qualified_name`` itself so
re-approving the same tool overwrites rather than accumulating (idempotent), and a
future ``revoke`` is a single ``store.delete((...), qualified_name)``.
"""

from __future__ import annotations

import time
from collections.abc import Iterator, Mapping

from langgraph.store.base import BaseStore, SearchItem


def _search_all(store: BaseStore, namespace: tuple[str, ...]) -> Iterator[SearchItem]:
    offset = 0
    while page := store.search(namespace, limit=100, offset=offset):
        yield from page
        if len(page) < 100:
            break
        offset += len(page)


def load_durable_grants(store: BaseStore, user_id: str, agent_id: str) -> set[str]:
    """Return the set of allow-always granted qualified names for this user+agent."""
    items = store.search(("permissions", user_id, agent_id))
    grants: set[str] = set()
    for item in items:
        qn = item.value.get("qualified_name")
        if qn:
            grants.add(qn)
    return grants


def save_durable_grant(store: BaseStore, user_id: str, agent_id: str, qualified_name: str) -> None:
    """Persist an allow-always grant. Idempotent (keyed on the qualified name)."""
    store.put(
        ("permissions", user_id, agent_id),
        qualified_name,
        {"qualified_name": qualified_name},
    )


def revoke_durable_grant(store: BaseStore, user_id: str, agent_id: str, qualified_name: str) -> None:
    """Remove a previously granted allow-always entry."""
    store.delete(("permissions", user_id, agent_id), qualified_name)


def session_of(configurable: Mapping[str, object]) -> str:
    return str(configurable.get("session_id") or configurable.get("thread_id") or "")


def load_session_grants(store: BaseStore, session_id: str) -> set[str]:
    try:
        return {str(item.key) for item in _search_all(store, ("session_grants", session_id)) if item.key}
    except Exception:
        return set()


def save_session_grant(store: BaseStore, session_id: str, grant_key: str, granted_by: str) -> None:
    store.put(("session_grants", session_id), grant_key,
              {"granted_by": granted_by, "created_at": time.time()})


def clear_session_grants(store: BaseStore, session_id: str) -> None:
    items = list(_search_all(store, ("session_grants", session_id)))
    for item in items:
        store.delete(("session_grants", session_id), item.key)
