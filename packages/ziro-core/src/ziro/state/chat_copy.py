"""Saved chats between a project's own folder and the home folder (``data.location``).

A project's chats live in ``~/.ziro/projects/<key>/data`` by default, because a chat saved in
the folder can carry approvals and a cloned repo can ship one. Chats made before that move
stay in ``<project>/.ziro/data``; this module copies them, when the person asks, from the
location that is not active into the one that is. It never moves or deletes the source.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from ziro.core.paths import (
    CONFIG_DIRNAME,
    home_data_dir,
    project_data_dir,
    resolve_project_dir,
    resolve_workspace_data_dir,
    resolve_workspace_root,
    uses_project_data,
)
from ziro.core.safepath import is_link, which_on_path

COMMAND = "ziro config copy-chats"
SETTING_HINT = ("To keep a project's chats in its own folder instead, set data: {location: project} "
                "in ~/.ziro/settings.yaml (trusted folders only) or ZIRO_DATA_LOCATION=project.")
_ANSWER_FILE = "chats-copy.json"
_MARK = ".copy-incomplete"  # in the destination while a copy runs: a crash leaves it, the next copy redoes it
# not chats, and the destination keeps its own: this session may hold its logs open, and an audit
# trail is never overwritten (the old one stays in the source)
_SKIP = frozenset({"logs", "audit"})
_SIDECARS = ("-wal", "-shm", "-journal")


@dataclass(frozen=True)
class Copy:
    src: Path
    dst: Path
    count: int


def _has_project() -> bool:
    from ziro.core.paths import _has_project as has

    return has()


def _chats_db(data: Path) -> Path:
    return data / "checkpoints.db"


def _ro(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)


def count_chats(data: Path) -> int:
    """Root threads saved in ``data`` (a subagent's ``<id>::sub::...`` is part of its parent)."""
    db = _chats_db(data)
    if not db.is_file():
        return 0
    try:
        con = _ro(db)
        try:
            row = con.execute("SELECT COUNT(DISTINCT thread_id) FROM checkpoints WHERE thread_id NOT LIKE '%::%'").fetchone()
        finally:
            con.close()
        return int(row[0]) if row else 0
    except (sqlite3.Error, ValueError, OSError):
        return 0


def _in_git_repo(root: Path) -> bool:
    return any((d / ".git").exists() for d in (root, *root.parents))


def tracked_by_git(root: Path) -> bool:
    """Whether git tracks a file under ``<root>/.ziro/data``: then the chats came with the repo.
    True when it cannot tell inside a repo (no git on PATH, git failed)."""
    from ziro.fs.tools import _GIT_SAFE  # the repo's own config must not run anything (fsmonitor)

    git = which_on_path("git")
    if git is None:
        return _in_git_repo(root)
    try:
        out = subprocess.run(
            [git, *_GIT_SAFE, "-C", str(root), "ls-files", "-z", "--", f"{CONFIG_DIRNAME}/data"],
            capture_output=True, timeout=15, stdin=subprocess.DEVNULL, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return _in_git_repo(root)
    if out.returncode == 0:
        return bool(out.stdout.strip(b"\0 \n"))
    return _in_git_repo(root)


def _link_inside(src: Path) -> Path | None:
    for path in (src.parent, src):
        if is_link(path):
            return path
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        for name in (*dirnames, *filenames):
            path = Path(dirpath) / name
            if is_link(path):
                return path
    return None


def blocker(src: Path, dst: Path, root: Path) -> str | None:
    """Why ``src`` may not be copied into ``dst`` (None when it may)."""
    from ziro.core.trust import is_trusted

    if not _chats_db(src).is_file():
        return f"no saved chats in {src}"
    if _chats_db(dst).exists() and not (dst / _MARK).exists():
        return f"{dst} already has saved chats; nothing was copied"
    if not is_trusted(root):
        return "this folder is not trusted: a saved chat can carry approvals"
    if src == project_data_dir(root) and tracked_by_git(root):
        return f"git tracks files under {CONFIG_DIRNAME}/data: those chats came with the repo"
    link = _link_inside(src)
    if link is not None:
        return f"{link} is a link; copy refused"
    return None


def answer_path() -> Path:
    return resolve_project_dir() / _ANSWER_FILE


def recorded_answer() -> str | None:
    try:
        data = json.loads(answer_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    answer = data.get("answer") if isinstance(data, dict) else None
    return answer if isinstance(answer, str) else None


def record_answer(answer: str, src: Path) -> None:
    from ziro.state.fileio import atomic_write_json

    path = answer_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, {"answer": answer, "from": str(src)})


def pair() -> tuple[Path, Path, Path] | None:
    """``(source, destination, workspace)``: the location that is not active, then the active one."""
    if not _has_project():
        return None
    root = resolve_workspace_root()
    active = resolve_workspace_data_dir()
    other = home_data_dir(root) if uses_project_data(root) else project_data_dir(root)
    return other, active, root


def pending_offer() -> Copy | None:
    """The one-time question: home is active and empty, the project folder has chats, no answer yet."""
    found = pair()
    if found is None:
        return None
    src, dst, root = found
    if src != project_data_dir(root) or recorded_answer() is not None or blocker(src, dst, root):
        return None
    count = count_chats(src)
    return Copy(src, dst, count) if count else None


def notice() -> str | None:
    """One line when the inactive location holds chats the active one lacks: text only, so it needs no
    trust and never opens the DB (the file is enough). Silent when git tracks the folder's data: those
    chats came with the repo."""
    from ziro.core.trust import is_trusted

    found = pair()
    if found is None:
        return None
    src, dst, root = found
    in_folder = src == project_data_dir(root)
    if _chats_db(dst).exists() or not _chats_db(src).is_file() or (in_folder and tracked_by_git(root)):
        return None
    head = f"Saved chats from before are in {src}; this run uses {dst}."
    if is_trusted(root):
        return f"{head} To bring them over: {COMMAND}"
    tail = " or start ziro with ZIRO_DATA_LOCATION=project" if in_folder else ""
    return f"{head} They are used only after you trust this folder (then run {COMMAND}){tail}."


_NOTED: set[str] = set()


def log_notice_once() -> None:
    """Non-interactive runs never copy: they log where the old chats are, once per process."""
    try:
        key = str(resolve_workspace_data_dir())
        if key in _NOTED:
            return
        _NOTED.add(key)
        line = notice()
    except Exception as exc:  # noqa: BLE001  a notice must never stop a run
        logger.debug("saved-chats notice skipped: {}", exc)
        return
    if line:
        logger.info(line)


def _sqlite_copy(src: Path, dst: Path) -> None:
    """A consistent copy of a live DB (its WAL included) through SQLite's backup API."""
    source = _ro(src)
    try:
        target = sqlite3.connect(dst)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def _is_sqlite(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _stage(src: Path, staging: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        here = Path(dirpath)
        rel = here.relative_to(src)
        if rel == Path("."):
            dirnames[:] = [d for d in dirnames if d not in _SKIP]
        (staging / rel).mkdir(parents=True, exist_ok=True)
        for name in filenames:
            path = here / name
            if name == _MARK or (name.endswith(_SIDECARS) and (here / name.rsplit("-", 1)[0]).is_file()):
                continue  # the backup carries the WAL; a sidecar copied beside it would corrupt the copy
            if _is_sqlite(path):
                _sqlite_copy(path, staging / rel / name)
            else:
                shutil.copy2(path, staging / rel / name)


def _merge(staged: Path, dst: Path) -> None:
    for entry in staged.iterdir():
        target = dst / entry.name
        if entry.is_dir():
            if target.exists() and not target.is_dir():
                target.unlink()
            target.mkdir(exist_ok=True)
            _merge(entry, target)
        else:
            if target.is_dir():
                shutil.rmtree(target)
            os.replace(entry, target)


def copy_chats(src: Path, dst: Path) -> int:
    """Copy ``src`` into ``dst`` and return the number of chats. ``src`` is never changed.

    Everything is staged next to ``dst`` first. The chats DB and then the thread list go in
    last, and a marker stays in ``dst`` until they are there, so a crash never leaves a copy
    that reads as complete: the next copy redoes it."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    staging = dst.parent / f".{dst.name}-copy-{uuid.uuid4().hex[:8]}"
    staging.mkdir()
    try:
        _stage(src, staging)
        dst.mkdir(exist_ok=True)
        (dst / _MARK).write_text(str(src), encoding="utf-8")
        last = [staging / "checkpoints.db", staging / "threads.json"]
        held = staging.parent / f"{staging.name}-last"
        held.mkdir()
        for path in last:
            if path.exists():
                os.replace(path, held / path.name)
        _merge(staging, dst)
        for path in last:
            if (held / path.name).exists():
                os.replace(held / path.name, dst / path.name)
        shutil.rmtree(held, ignore_errors=True)
        (dst / _MARK).unlink()
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(staging.parent / f"{staging.name}-last", ignore_errors=True)
    return count_chats(dst)
