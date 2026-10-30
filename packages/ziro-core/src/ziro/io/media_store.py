"""Per-thread, content-addressed media blobs.

LangGraph checkpoints the whole message list at every step, so inline base64
would be duplicated per step. State keeps only a key; ``media_filter`` reads
the bytes back right before an LLM call."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import uuid
from collections.abc import Iterable
from pathlib import Path

from ziro.core.paths import DATA_DIR

_KEY = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*/[0-9a-f]{64}\.[a-z0-9]+$")


def media_root() -> Path:
    return DATA_DIR / "media"


def _legacy_dir(thread_id: str) -> str:
    """The pre-#219 dir name: not injective ("a b" and "a_b" share one). Old keys still point there."""
    sanitized = re.sub(r"[^A-Za-z0-9_.-]", "_", thread_id) or "_"
    if re.match(r"^\.+$", sanitized):
        return "_"
    # _KEY rejects a leading "." or "-", so those threads' blobs would read back missing
    return sanitized if re.match(r"[A-Za-z0-9_]", sanitized) else "_" + sanitized


def thread_dir(thread_id: str) -> str:
    # the hash of the raw id keeps ids that sanitize alike ("a b", "a_b") apart (#219), so the
    # readable prefix can be cut short enough for Windows' 260-char paths (nested subagent ids)
    digest = hashlib.sha256(thread_id.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return f"{_legacy_dir(thread_id)[:48]}-{digest}"


def put(data: bytes, ext: str, thread_id: str) -> str:
    sha = hashlib.sha256(data).hexdigest()
    key = f"{thread_dir(thread_id)}/{sha}{ext.lower()}"
    target = media_root() / key
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        tmp.write_bytes(data)
        try:
            tmp.replace(target)
        except OSError:  # a concurrent writer won the race (Windows PermissionError et al.)
            tmp.unlink(missing_ok=True)
            if not target.is_file():
                raise
    return key


def get(key: str) -> bytes | None:
    if not _KEY.match(key):
        return None  # keys come from state; never follow anything path-like
    try:
        return (media_root() / key).read_bytes()
    except OSError:
        return None


def clear_thread(thread_id: str, others: Iterable[str] = ()) -> None:
    """Remove ``thread_id``'s media, and its and its subagents' pre-#219 dirs unless an id in
    ``others`` maps there too.

    shortcut: unindexed threads (namespaced subagent/job ids) are not in ``others``; their legacy
    dir is only at risk if an indexed id sanitizes to the same name, or if it is named like a child of
    ``thread_id`` (``<id>__sub__<agent>__<n>``). Drop once legacy dirs age out."""
    root = media_root()
    shutil.rmtree(root / thread_dir(thread_id), ignore_errors=True)
    others = set(others)
    known = {_fold(_legacy_dir(t)) for t in others}
    legacy = _legacy_dir(thread_id)
    if _fold(legacy) not in known:
        shutil.rmtree(root / legacy, ignore_errors=True)
    # a child ran on "<id>::sub::<agent>::<n>" (never indexed): its old dir is "<id>__sub__<agent>__<n>",
    # a name no new-style dir has (they end in "-<hash>"); keep it if another id's child could own it
    prefix = _legacy_dir(f"{thread_id}::sub::")
    claimed = {_fold(_legacy_dir(f"{t}::sub::")) for t in others}
    try:
        names = [p.name for p in root.iterdir() if p.name.startswith(prefix)]
    except OSError:
        return
    for name in names:
        folded = _fold(name)
        if re.fullmatch(r".*__\d+", name) and folded not in known and not folded.startswith(tuple(claimed)):
            shutil.rmtree(root / name, ignore_errors=True)


def _fold(name: str) -> str:
    """Names one dir: macOS/Windows ignore case ("A_b" is "a_b"), Windows drops trailing dots ("a." is "a")."""
    return name.lower().rstrip(".") if os.name == "nt" else name.lower()
