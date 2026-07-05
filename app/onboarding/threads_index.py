"""F28 — the per-workspace threads index (``<DATA_DIR>/threads.json``).

Metadata only (user, agent, title, timestamps) — checkpoints remain the source
of truth for content. Written at turn completion; backfilled once from an
existing checkpoint DB so pre-F28 installs see their old threads."""
from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

from app.onboarding.fileio import atomic_write_json, load_json, monotonic_now

_TITLE_MAX = 60
# {user}_{agent}_{8 hex} — user/agent may themselves contain '_', so backfill
# matches the agent segment against the KNOWN agent ids instead of guessing.
_SUFFIX_RE = re.compile(r"^(?P<base>.+)_(?P<hex>[0-9a-f]{8})$")


def index_path() -> Path:
    from app.core.paths import resolve_workspace_data_dir

    return resolve_workspace_data_dir() / "threads.json"


def load_index() -> dict[str, dict]:
    return load_json(index_path())


def threads_for(user_id: str) -> list[tuple[str, dict]]:
    """This user's threads, most recent activity first."""
    idx = load_index()
    rows = [(tid, e) for tid, e in idx.items()
            if isinstance(e, dict) and e.get("user") == user_id]
    rows.sort(key=lambda r: r[1].get("last_at", ""), reverse=True)
    return rows


def title_from_content(content: object) -> str:
    """First-message text → a ≤60-char, whitespace-collapsed title. Handles the
    multimodal block-list form of ``HumanMessage.content``."""
    if isinstance(content, list):
        text = " ".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    else:
        text = str(content or "")
    return " ".join(text.split())[:_TITLE_MAX]


def record_turn(thread_id: str, user_id: str, agent_id: str, content: object) -> None:
    """Upsert at turn completion: ``created_at``/``title`` once, ``last_at``
    every turn. Namespaced ids (subagent/job threads) are never indexed."""
    if "::" in thread_id:
        return
    idx = load_index()
    entry = idx.setdefault(thread_id, {
        "user": user_id, "agent": agent_id, "title": "", "created_at": monotonic_now(),
        "title_source": "fallback",
    })
    if not entry.get("title"):
        entry["title"] = title_from_content(content)
        entry["title_source"] = "fallback"
    entry["user"], entry["agent"] = user_id, agent_id
    entry["last_at"] = monotonic_now()
    atomic_write_json(index_path(), idx)


def set_title(thread_id: str, title: str, *, source: str = "llm") -> bool:
    """Upgrade a fallback title (LLM-generated names, spec §6). Never overwrites
    an existing "llm" title; empty/unknown → no write. Returns True if applied."""
    clean = " ".join(title.split()).strip("'\"").strip()[:_TITLE_MAX]
    if not clean:
        return False
    idx = load_index()
    entry = idx.get(thread_id)
    if not isinstance(entry, dict) or entry.get("title_source") == "llm":
        return False
    entry["title"] = clean
    entry["title_source"] = source
    atomic_write_json(index_path(), idx)
    return True


def delete_entry(thread_id: str) -> bool:
    """Drop ``thread_id`` from the index (atomic write). Returns whether it
    existed. Config-free, no new imports — never raises."""
    idx = load_index()
    existed = thread_id in idx
    idx.pop(thread_id, None)
    atomic_write_json(index_path(), idx)
    return existed


def _parse_thread_id(thread_id: str, agent_ids: list[str]) -> tuple[str, str] | None:
    """``{user}_{agent}_{hex8}`` → (user, agent), matching agent against the
    known ids (longest first — both segments may contain '_')."""
    m = _SUFFIX_RE.match(thread_id)
    if not m:
        return None
    base = m.group("base")
    for aid in sorted(agent_ids, key=len, reverse=True):
        if base.endswith("_" + aid):
            user = base[: -(len(aid) + 1)]
            if user:
                return user, aid
    return None


def owner_agent(thread_id: str) -> str | None:
    """The agent that CREATED ``thread_id`` (embedded in the id itself), or
    ``None`` if the id can't be parsed against the known agent ids. Config-free
    (``all_agent_profiles`` never imports ``app.core.config``) and never raises —
    used to bind ``memory_scope`` to the thread across an in-place agent switch
    (N2: memory follows the conversation, not the live agent)."""
    try:
        from app.core.agent_profiles import all_agent_profiles

        agent_ids = [p.agent_id for p in all_agent_profiles()]
        parsed = _parse_thread_id(thread_id, agent_ids)
        return parsed[1] if parsed else None
    except Exception:  # noqa: BLE001 — callers fall back to the live agent_id
        return None


def backfill_if_missing() -> None:
    """One-time: no ``threads.json`` yet but a checkpoint DB exists → seed
    untitled entries from its distinct thread ids. Best-effort on both
    backends; any failure leaves the index absent (index-forward from there)."""
    if index_path().is_file():
        return
    thread_ids: list[str] = []
    from app.core.paths import resolve_workspace_data_dir

    db = resolve_workspace_data_dir() / "checkpoints.db"
    if db.is_file():
        try:
            con = sqlite3.connect(db)
            try:
                thread_ids = [r[0] for r in con.execute(
                    "SELECT DISTINCT thread_id FROM checkpoints"
                )]
            finally:
                con.close()
        except sqlite3.Error:
            return
    elif os.getenv("DATABASE_URL"):
        try:  # prod: best-effort, never fatal, no hard psycopg dependency here
            import psycopg

            with psycopg.connect(os.environ["DATABASE_URL"]) as pg_con:
                thread_ids = [r[0] for r in pg_con.execute(
                    "SELECT DISTINCT thread_id FROM checkpoints"
                )]
        except Exception:  # noqa: BLE001
            return
    if not thread_ids:
        return
    try:  # never raise: a failure here leaves the index absent (index-forward)
        from app.core.agent_profiles import all_agent_profiles

        agent_ids = [p.agent_id for p in all_agent_profiles()]
        idx: dict[str, dict] = {}
        stamp = monotonic_now()
        for tid in thread_ids:
            if "::" in tid:
                continue
            parsed = _parse_thread_id(tid, agent_ids)
            if parsed is None:
                continue
            user, agent = parsed
            idx[tid] = {"user": user, "agent": agent, "title": "",
                        "created_at": stamp, "last_at": stamp,
                        "title_source": "fallback"}
        atomic_write_json(index_path(), idx)
    except Exception:  # noqa: BLE001
        return
