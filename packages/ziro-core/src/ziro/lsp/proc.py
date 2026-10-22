"""Ending a language server: the one kill helper Task 5's ``LspServer`` uses."""

from __future__ import annotations

import asyncio
import contextlib

from ziro.core.proctree import kill_tree


async def kill_server(proc: asyncio.subprocess.Process, *, reap_timeout_s: float = 5.0) -> None:
    """Kill the server's whole process group and reap it. Idempotent, never raises.

    A server is spawned with ``start_new_session=True``, so its children (the ``tsserver`` a
    ``typescript-language-server`` starts, the node child of an npm ``.cmd`` shim) share its
    group. The group is signalled even when the leader already exited (a crashed server): its
    children outlive it and are the ones that leak. A group with no member left is a no-op
    (the kernel does not reuse a pid while its group still has members)."""
    if proc.stdin is not None:
        with contextlib.suppress(Exception):
            proc.stdin.close()
    kill_tree(proc)
    with contextlib.suppress(asyncio.TimeoutError, ProcessLookupError):
        await asyncio.wait_for(proc.wait(), reap_timeout_s)
