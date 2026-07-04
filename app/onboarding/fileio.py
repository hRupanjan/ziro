"""Atomic, tolerant file IO for the onboarding state files.

Every write goes to a temp file in the same directory then ``os.replace``, so
a crash mid-write can never leave a truncated registry/index; every read
treats a missing or corrupt file as empty (these files are rebuildable
metadata, never the source of truth)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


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
