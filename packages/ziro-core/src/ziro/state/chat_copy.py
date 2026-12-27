"""Saved chats between a project's own folder and the home folder (``data.location``).

A project's chats live in ``~/.ziro/projects/<key>/data`` by default, because a chat saved in
the folder can carry approvals and a cloned repo can ship one. Chats made before that move
stay in ``<project>/.ziro/data``; this module copies them, when the person asks, from the
location that is not active into the one that is. It adds the chats the active location
lacks, and never changes the source or a chat that is already there.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import uuid
from contextlib import closing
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
# not chats, and the destination keeps its own: this session may hold its logs open, and an audit
# trail is never overwritten (the old one stays in the source)
_SKIP = frozenset({"logs", "audit"})
# The tables of checkpoints.db, and what in a row names a chat: all of them must be among the copied ones.
_THREAD_COLUMNS = {"checkpoints": ("thread_id",), "writes": ("thread_id",),
                   "spawn_record": ("root_thread", "COALESCE(parent_thread, root_thread)")}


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


def _roots(data: Path) -> set[str]:
    """Root threads saved in ``data`` (a subagent's ``<id>::sub::...`` is part of its parent)."""
    db = _chats_db(data)
    if not db.is_file():
        return set()
    try:
        with closing(_ro(db)) as con:
            return {str(t).split("::", 1)[0] for (t,) in con.execute("SELECT DISTINCT thread_id FROM checkpoints")}
    except (sqlite3.Error, ValueError, OSError):
        return set()


def new_chats(src: Path, dst: Path) -> set[str]:
    """The chats of ``src`` that ``dst`` lacks. One with the same id in both stays as it is in ``dst``."""
    return _roots(src) - _roots(dst)


def titles(copy: Copy) -> list[str]:
    """The newest few titles among the chats to copy, so the person can tell whether they made them."""
    from ziro.plugins.text import clean_text
    from ziro.state.fileio import load_json

    missing = new_chats(copy.src, copy.dst)
    found = [e for t, e in load_json(copy.src / "threads.json").items()
             if t in missing and isinstance(e, dict) and e.get("title")]
    found.sort(key=lambda e: str(e.get("last_at", "")), reverse=True)
    return [clean_text(e["title"], 60) for e in found[:3]]


def _in_git_repo(root: Path) -> bool:
    # A worktree's or submodule's `.git` is a file; an empty `.git` folder is no repo.
    return any((d / ".git").is_file() or (d / ".git" / "HEAD").exists() for d in (root, *root.parents))


def tracked_by_git(root: Path) -> bool:
    """Whether git tracks a file under ``<root>/.ziro/data``: then the chats came with the repo.
    True when it cannot tell inside a repo (no git on PATH, git failed)."""
    from ziro.fs.tools import _GIT_SAFE  # the repo's own config must not run anything (fsmonitor)

    git = which_on_path("git")
    if git is None:
        return _in_git_repo(root)
    try:
        out = subprocess.run(
            [git, *_GIT_SAFE, "-C", str(root), "ls-files", "-z", "--recurse-submodules", "--",
             f":(icase){CONFIG_DIRNAME}/data"],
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
    if not is_trusted(root):
        return "this folder is not trusted: a saved chat can carry approvals"
    if src == project_data_dir(root) and tracked_by_git(root):
        return f"git tracks files under {CONFIG_DIRNAME}/data: those chats came with the repo"
    link = _link_inside(src) or (_link_inside(dst) if dst == project_data_dir(root) else None)
    if link is not None:
        return f"{link} is a link; copy refused"
    if not _roots(src):
        return f"no chats could be read in {src}"
    if not new_chats(src, dst):
        return f"every chat in {src} is already in {dst}"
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
    return Copy(src, dst, len(new_chats(src, dst)))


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
    head = f"Found saved chats in {src}; this run uses {dst}."
    if is_trusted(root):
        return f"{head} To bring them over: {COMMAND}"
    return f"{head} If you made them, trust this folder and run {COMMAND}."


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


def _copy_new(src: Path, dst: Path) -> None:
    """Copy a file or folder that ``dst`` lacks, whole or not at all: a crash leaves nothing half under its name."""
    if dst.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(f".{uuid.uuid4().hex[:8]}.part")
    try:
        if src.is_dir():
            shutil.copytree(src, part)
        else:
            shutil.copy2(src, part)
        os.replace(part, dst)
    finally:
        if part.is_dir():
            shutil.rmtree(part, ignore_errors=True)
        else:
            part.unlink(missing_ok=True)


def _columns(con: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [row[1] for row in con.execute(f"PRAGMA {schema}.table_info({table})")]


def _copy_threads(src: Path, dst: Path, chats: set[str]) -> None:
    """Add the rows of ``chats`` to ``dst`` in one transaction. Reads a live DB as it is, its WAL included.
    The tables are always ziro's own: a table definition from the source would rule every later chat."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    from ziro.subagents.records import _SQLITE_SCHEMA

    with closing(_ro(src)) as old:
        vacuum, version = (int(old.execute(f"PRAGMA {p}").fetchone()[0]) for p in ("auto_vacuum", "user_version"))
    with closing(sqlite3.connect(dst.resolve().as_uri(), uri=True, timeout=30, isolation_level=None)) as con:
        if not con.execute("SELECT 1 FROM sqlite_master").fetchone():  # new: maintained as the old one was
            con.execute(f"PRAGMA auto_vacuum = {vacuum}")
            con.execute(f"PRAGMA user_version = {version}")
        SqliteSaver(con).setup()
        for statement in _SQLITE_SCHEMA:
            con.execute(statement)
        # after the setup: its journal_mode would also go to the read-only source
        con.execute("ATTACH DATABASE ? AS old", (f"{src.resolve().as_uri()}?mode=ro",))
        con.create_function("copied", 1, lambda thread: str(thread).split("::", 1)[0] in chats)
        con.execute("BEGIN IMMEDIATE")
        for table, threads in _THREAD_COLUMNS.items():
            theirs = _columns(con, "old", table)
            columns = ", ".join(c for c in _columns(con, "main", table) if c in theirs)
            if columns:
                con.execute(f"INSERT OR IGNORE INTO main.{table} ({columns}) SELECT {columns} FROM old.{table} WHERE "
                            + " AND ".join(f"copied({t})" for t in threads))
        con.execute("COMMIT")  # an error before this line leaves dst's chats as they were


def copy_chats(src: Path, dst: Path) -> int:
    """Add the chats of ``src`` that ``dst`` (the active location) lacks; return how many.

    Their files go first, then the chats in one transaction, and the thread list last. So a failure
    leaves at most files no chat uses, and the next copy still finds the chats missing."""
    from ziro.state.fileio import load_json
    from ziro.state.threads_index import _edit

    chats = new_chats(src, dst)
    if not chats:
        return 0
    in_folder = src == project_data_dir()
    for entry in src.iterdir():
        if entry.name in _SKIP or entry.name.startswith(("threads.json", "checkpoints.db")):
            continue
        # A document index is one unit in several files, so it is never mixed with another.
        whole = entry.is_file() or entry.name.startswith("faiss_")
        for path in [entry] if whole else [p for p in entry.rglob("*") if p.is_file()]:
            _copy_new(path, dst / path.relative_to(src))
    dst.mkdir(parents=True, exist_ok=True)
    with _edit() as index:
        for thread, value in load_json(src / "threads.json").items():
            # an entry without a flavour is from before flavours, and one would archive the whole list
            if thread in chats and isinstance(value, dict) and "flavour" in value:
                # a chat from the folder may not start in auto mode or switch a plugin on
                index[thread] = {k: v for k, v in value.items() if not in_folder or k not in ("mode", "plugins")}
        _copy_threads(_chats_db(src), _chats_db(dst), chats)  # the list is saved only when this worked
    return len(chats)
