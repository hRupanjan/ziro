"""Atomic, tolerant file IO for the onboarding state files.

Every write goes to a temp file in the same directory then ``os.replace``, so
a crash mid-write can never leave a truncated registry/index; every read
treats a missing or corrupt file as empty (these files are rebuildable
metadata, never the source of truth)."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

_last_stamp = ""


def monotonic_now() -> str:
    """UTC ISO timestamp, strictly increasing within this process. Callers that
    MRU-sort on a stamp column (``threads_index.threads_for``, ``users.list_users``)
    need distinct stamps across consecutive calls — the OS clock tick can be
    coarser than a microsecond (Windows), so a tie with the previous stamp is
    bumped by 1µs. Shared (not per-module) so any two call sites in the same
    process — even across ``users.py`` and ``threads_index.py`` — still order
    strictly relative to each other."""
    global _last_stamp
    stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    if stamp <= _last_stamp:
        stamp = (
            datetime.fromisoformat(_last_stamp) + timedelta(microseconds=1)
        ).isoformat(timespec="microseconds")
    _last_stamp = stamp
    return stamp


def load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing / corrupt → empty
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_write(path: Path, text: str, *, secret: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        if secret:
            try:
                os.chmod(tmp, 0o600)  # best-effort; no-op semantics on Windows
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str, *, secret: bool = False) -> None:
    _atomic_write(path, text, secret=secret)


def atomic_write_json(path: Path, data: dict) -> None:
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))
