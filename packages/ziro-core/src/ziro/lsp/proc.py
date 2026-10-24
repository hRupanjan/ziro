"""Ending a language server: the one kill helper Task 5's ``LspServer`` uses."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Sequence

import psutil

from ziro.core import winjob
from ziro.core.proctree import kill_tree


def tree_snapshot(proc: asyncio.subprocess.Process) -> list[psutil.Process]:
    """Every descendant of a live leader (empty once it was reaped: its pid may be someone else's).
    Take it BEFORE asking the server to exit: a leader that exits on its own leaves its children
    reparented to init, where no parent walk finds them."""
    if proc.returncode is None:
        with contextlib.suppress(psutil.Error):
            return psutil.Process(proc.pid).children(recursive=True)
    return []


def kill_server_now(proc: asyncio.subprocess.Process, known: Sequence[psutil.Process] = ()) -> None:
    """Synchronously kill the server's process group AND every descendant that left it.

    A grandchild that called ``setsid`` or double-forked is outside the group, so the group kill
    misses it; it is still in the leader's process tree while the leader lives. The tree is
    snapshotted (now, plus any earlier ``known`` snapshot) before the group dies and each member is
    killed by pid, skipping a pid whose create time changed (``is_running``), so a reused pid is
    not hit.

    Residual: a daemonised grandchild already reparented to init (its parent died before any
    snapshot, e.g. the leader crashed on its own) is out of reach without a cgroup or
    ``PR_SET_CHILD_SUBREAPER``. Never raises."""
    kids = [*known, *tree_snapshot(proc)]
    kill_tree(proc)
    winjob.terminate(proc.pid)  # Windows: the orphans of a leader that crashed first, and double-forked children
    for kid in kids:
        with contextlib.suppress(psutil.Error):
            if kid.is_running():
                kid.kill()


async def kill_server(proc: asyncio.subprocess.Process, *, reap_timeout_s: float = 5.0) -> None:
    """Kill the server's whole process tree and reap it. Idempotent, never raises (see
    ``kill_server_now`` for the descendants that escape the group).

    A server is spawned with ``start_new_session=True``, so its children (the ``tsserver`` a
    ``typescript-language-server`` starts, the node child of an npm ``.cmd`` shim) share its
    group. The group is signalled even when the leader already exited (a crashed server): its
    children outlive it and are the ones that leak. A group with no member left is a no-op
    (the kernel does not reuse a pid while its group still has members)."""
    if proc.stdin is not None:
        with contextlib.suppress(Exception):
            proc.stdin.close()
    kill_server_now(proc)
    with contextlib.suppress(asyncio.TimeoutError, ProcessLookupError):
        await asyncio.wait_for(proc.wait(), reap_timeout_s)
