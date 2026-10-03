"""Per-thread, content-addressed media blobs.

LangGraph checkpoints the whole message list at every step, so inline base64
would be duplicated per step. State keeps only a key; ``media_filter`` reads
the bytes back right before an LLM call."""

from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path

from ziro.core.paths import DATA_DIR

_KEY = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*/[0-9a-f]{64}\.[a-z0-9]+$")


def media_root() -> Path:
    return DATA_DIR / "media"


def _dir_name(thread_id: str) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9_.-]", "_", thread_id) or "_"
    return "_" if re.match(r"^\.+$", sanitized) else sanitized


def put(data: bytes, ext: str, thread_id: str) -> str:
    sha = hashlib.sha256(data).hexdigest()
    key = f"{_dir_name(thread_id)}/{sha}{ext.lower()}"
    target = media_root() / key
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    return key


def get(key: str) -> bytes | None:
    if not _KEY.match(key):
        return None  # keys come from state; never follow anything path-like
    try:
        return (media_root() / key).read_bytes()
    except OSError:
        return None


def clear_thread(thread_id: str) -> None:
    shutil.rmtree(media_root() / _dir_name(thread_id), ignore_errors=True)
