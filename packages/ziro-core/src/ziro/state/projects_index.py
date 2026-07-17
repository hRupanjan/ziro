"""The projects index (``~/.ziro/projects.json``): ``key -> {path, last_seen}``.

Two jobs: heal an orphaned memory dir when a repo moves (path gone, key still
known), and serve as a gateway's ``GET /projects`` source. Rebuildable
metadata, never a source of truth — a corrupt file reads as empty. Mirrors
``ziro/state/threads_index.py``; all writes go through the atomic helpers in
``ziro/state/fileio.py``.
"""
from __future__ import annotations

from pathlib import Path

from ziro.core.paths import resolve_user_root, workspace_key
from ziro.state.fileio import atomic_write_json, load_json, monotonic_now


def _index_path() -> Path:
    return resolve_user_root() / "projects.json"


def _load() -> dict:
    data = load_json(_index_path())
    projects = data.get("projects")
    return projects if isinstance(projects, dict) else {}


def register_project(workspace: Path) -> str:
    """Upsert this workspace into the index and return its key."""
    key = workspace_key(workspace)
    projects = _load()
    projects[key] = {
        "path": str(workspace.resolve()),
        "last_seen": monotonic_now(),
    }
    atomic_write_json(_index_path(), {"projects": projects})
    return key


def lookup_path(key: str) -> str | None:
    entry = _load().get(key)
    return entry.get("path") if isinstance(entry, dict) else None


def list_projects() -> list[dict]:
    """All known projects, most-recently-seen first."""
    out = [{"key": k, **v} for k, v in _load().items() if isinstance(v, dict)]
    out.sort(key=lambda p: p.get("last_seen", ""), reverse=True)
    return out
