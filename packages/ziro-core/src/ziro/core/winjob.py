"""Windows Job Objects: a process tree that dies together, whatever way its leader ended.

POSIX has process groups, so ``killpg`` reaches a server's children even when the server crashed first. Windows
has no group to signal, and ``taskkill /T`` walks parent ids, which an orphan no longer has: a language server
that crashed left its helper process running, and a ziro that was killed (a closed console window, ``taskkill``)
left every server behind. A job object holds the server and everything it starts afterwards; closing the job (or
this process dying, which closes its handle) terminates all of it.

``adopt`` is meant for a process that was created suspended (``CREATE_SUSPENDED``): it joins the job BEFORE it
runs, so nothing it starts can escape, then it is resumed. Everything here is a no-op off Windows and never
raises: a process already inside a job that forbids nesting just runs without one."""

from __future__ import annotations

import sys
import threading

__all__ = ["CREATE_SUSPENDED", "adopt", "process_handle", "terminate"]

CREATE_SUSPENDED = 0x00000004

_JOBS: dict[int, int] = {}  # pid -> job handle, for the processes adopted and not yet terminated
_LOCK = threading.Lock()

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_SUSPEND_RESUME = 0x0800


def _create_job() -> int | None:
    if sys.platform != "win32":  # also tells mypy the ctypes.WinDLL calls below are Windows-only
        return None
    import ctypes
    from ctypes import wintypes

    class _Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
        ]

    class _Io(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _Extended(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _Basic), ("IoInfo", _Io), ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _Extended()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info),
                                       ctypes.sizeof(info)):
        k32.CloseHandle(job)
        return None
    return int(job)


def process_handle(proc: object) -> int | None:
    """The handle a ``subprocess.Popen`` or an asyncio process already holds for its child (full access, so no
    ``OpenProcess`` can be refused), or None. Never raises."""
    handle = getattr(proc, "_handle", None)
    if handle is None:
        transport = getattr(proc, "_transport", None)
        handle = getattr(transport.get_extra_info("subprocess"), "_handle", None) if transport else None
    try:
        return int(handle) if handle is not None else None
    except Exception:  # noqa: BLE001 - a handle that cannot be read is the old path
        return None


def _assign_and_resume(job: int, pid: int, *, resume: bool, handle: int | None = None) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    opened = handle is None
    h = handle or k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE | _PROCESS_SUSPEND_RESUME, False, pid)
    joined = False
    resume_h = h
    try:
        if h:
            joined = bool(k32.AssignProcessToJobObject(job, h))
    finally:
        if resume:  # always, even when the full open was refused: a suspended process that is never resumed hangs its caller
            if not resume_h:
                resume_h = k32.OpenProcess(_PROCESS_SUSPEND_RESUME, False, pid)
            if resume_h:
                ntdll = ctypes.WinDLL("ntdll")
                ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
                ntdll.NtResumeProcess(resume_h)
                if resume_h is not h:
                    k32.CloseHandle(resume_h)
        if opened and h:
            k32.CloseHandle(h)
    return joined


def adopt(pid: int, *, resume: bool = False, handle: int | None = None) -> bool:
    """Put ``pid`` (and so everything it starts) into a job that is killed with it. ``resume`` resumes a process
    that was created ``CREATE_SUSPENDED``, whether or not it could join. True when it joined. ``handle`` is the one
    the launcher holds (see ``process_handle``): it is used instead of opening the pid again."""
    if sys.platform != "win32":
        return False
    job: int | None = None
    try:
        job = _create_job()
        # no job (creation failed): job 0 cannot be joined, but a suspended process is still resumed
        joined = _assign_and_resume(job or 0, pid, resume=resume, handle=handle)
    except Exception:  # noqa: BLE001 - no job object is the old behaviour, never an error
        joined = False
        if resume:
            try:
                _assign_and_resume(0, pid, resume=True, handle=handle)
            except Exception:  # noqa: BLE001
                pass
    if not joined:
        if job:
            _close(job)
        return False
    with _LOCK:
        _JOBS[pid] = job  # type: ignore[assignment]  # joined implies a job
    return True


def _close(job: int) -> None:
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle(job)


def terminate(pid: int) -> None:
    """Kill every process the job of ``pid`` still holds, orphans included, and drop the job. Never raises."""
    if sys.platform != "win32":
        return
    with _LOCK:
        job = _JOBS.pop(pid, None)
    if job is None:
        return
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateJobObject(job, 1)
        _close(job)
    except Exception:  # noqa: BLE001 - the tree kill already ran
        pass
