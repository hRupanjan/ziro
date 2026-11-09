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


def is_alive(pid: int, identity: dict | None = None, *, access_denied_alive: bool = False) -> bool:
    """True if ``pid`` is live AND (when ``identity`` is given) still the SAME
    process. A start-time mismatch ⇒ False: the PID was reused, so the shell we
    recorded is gone. Never raises.

    ``access_denied_alive``: a process we may not inspect counts as ALIVE. The
    turn-open marker asks for it (f45 4.5): "cannot look" must never read as
    "crashed", since that would offer to resume a turn a live process is running.
    ``proc_identity`` keeps its own reading (denied ⇒ unknown/dead)."""
    try:
        create_time = psutil.Process(pid).create_time()
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return False
    except psutil.AccessDenied:
        return access_denied_alive
    except Exception:  # noqa: BLE001 — callers may conservatively treat unknown owners as alive
        return access_denied_alive
    if identity is None:
        return True
    # create_time is the reliable discriminator (cmdline can be stripped/altered);
    # compare it with a small epsilon for float/clock jitter across a serialize
    # round-trip.
    want = identity.get("create_time")
    if want is None:
        return True
    if abs(float(create_time) - float(want)) > 1.0:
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
