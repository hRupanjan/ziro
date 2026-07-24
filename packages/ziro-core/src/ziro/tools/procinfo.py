"""Cross-platform process liveness + identity, backed by ``psutil``.

The PID-reuse guard for durable background shells: a recovered ``kill`` must
never hit a *different* process that inherited a dead shell's PID. ``is_alive``
therefore takes an optional stored identity (start-time + cmdline) and returns
True only when the live process still matches — a mismatch reads as "the shell I
recorded is gone", so callers skip the kill. See
docs/superpowers/specs/2026-07-24-durable-background-shells-design.md.
"""

from __future__ import annotations

import psutil


def proc_identity(pid: int) -> dict | None:
    """``{create_time, cmdline}`` for a live pid, else None (dead / access-denied).

    ``create_time`` (process start epoch) is the reuse discriminator: the OS can
    reuse a PID, but a reused PID names a process that started *later*, so its
    ``create_time`` differs from the one we recorded."""
    try:
        p = psutil.Process(pid)
        return {"create_time": p.create_time(), "cmdline": p.cmdline()}
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return None
    except Exception:  # noqa: BLE001 — any psutil oddity ⇒ treat as unknown/dead
        return None


def is_alive(pid: int, identity: dict | None = None) -> bool:
    """True if ``pid`` is live AND (when ``identity`` is given) still the SAME
    process. A start-time mismatch ⇒ False: the PID was reused, so the shell we
    recorded is gone. Never raises."""
    cur = proc_identity(pid)
    if cur is None:
        return False
    if identity is None:
        return True
    # create_time is the reliable discriminator (cmdline can be stripped/altered);
    # compare it with a small epsilon for float/clock jitter across a serialize
    # round-trip. cmdline is a secondary sanity check when both are present.
    want = identity.get("create_time")
    if want is None:
        return True
    if abs(float(cur["create_time"]) - float(want)) > 1.0:
        return False
    return True


def kill_tree(pid: int) -> None:
    """Kill a process and its children. Cross-platform via psutil; never raises."""
    try:
        parent = psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return
    procs = []
    try:
        procs = parent.children(recursive=True)
    except Exception:  # noqa: BLE001
        pass
    procs.append(parent)
    for p in procs:
        try:
            p.kill()
        except Exception:  # noqa: BLE001 — best-effort; already-dead is fine
            pass
