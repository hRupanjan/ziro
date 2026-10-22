import asyncio
import sys

import pytest

from ziro.lsp.proc import kill_server

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")


def _alive(pid: int) -> bool:
    import psutil

    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


async def _spawn(script: str):
    return await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True)


_CHILD = ("import subprocess,sys,time; D=subprocess.DEVNULL; "
          "c=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],stdin=D,stdout=D,stderr=D); "
          "print(c.pid, flush=True); ")


async def test_kill_server_kills_the_children_of_a_leader_that_is_still_running():
    proc = await _spawn(_CHILD + "time.sleep(60)")
    child = int((await proc.stdout.readline()).decode())
    try:
        await kill_server(proc)
        assert proc.returncode is not None
        for _ in range(100):
            if not _alive(child):
                break
            await asyncio.sleep(0.05)
        assert not _alive(child)
    finally:
        if _alive(child):
            import os, signal
            os.kill(child, signal.SIGKILL)


async def test_kill_server_kills_the_children_of_a_leader_that_already_exited():
    # a crashed server: the leader is gone but its child (a tsserver) lives on in the group
    proc = await _spawn(_CHILD)
    child = int((await proc.stdout.readline()).decode())
    try:
        await asyncio.wait_for(proc.wait(), 5)
        assert _alive(child)
        await kill_server(proc)
        for _ in range(100):
            if not _alive(child):
                break
            await asyncio.sleep(0.05)
        assert not _alive(child)
        await kill_server(proc)  # idempotent
    finally:
        if _alive(child):
            import os, signal
            os.kill(child, signal.SIGKILL)
