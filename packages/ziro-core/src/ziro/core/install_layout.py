"""The versioned install layout, and the pointer that selects the live version.

Ziro used to install into a single ``~/.ziro/venv`` that ``ziro upgrade`` then
rewrote in place. On Windows that can never work: the running ``ziro.exe`` is a
mapped image, so pip's uninstall step dies with ``WinError 32`` and leaves a
half-removed dist behind. Waiting for the launcher to exit only narrows the
window; a second session, or a dependency whose ``.pyd`` is already loaded,
still loses the race.

So nothing that is running is ever written. Each release gets its own
environment and a pointer file names the live one::

    ~/.ziro/
      current            "0.2.11"          <- the version the shims run
      previous           "0.2.10"          <- rollback target
      versions/0.2.11/   a venv
      versions/0.2.10/   the previous venv
      tools/             the uv used to build them (optional)
      venv/              the pre-0.2.12 layout, removed once migrated

An upgrade builds ``versions/<new>`` to completion, verifies it, and only then
replaces ``current`` with :func:`os.replace`. A failure anywhere before that
leaves the live install untouched, and the shims keep resolving through the
pointer without being rewritten.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

from ziro.core.paths import resolve_user_root

# Entry points from pyproject [project.scripts]; `ziro` is the one users type.
SHIMS = ("ziro", "ziro-once", "manage-agents")

# A directory name we are willing to create and delete under versions/. PEP 440
# allows all of these; anything else (a separator, ``..``) is not a version we
# resolved from an index and must never reach a path join or an rmtree.
_SAFE_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+!-]*$")

_IS_WINDOWS = sys.platform == "win32"


def is_safe_version(version: str) -> bool:
    """True when ``version`` is usable as a directory name under ``versions/``."""
    return bool(_SAFE_VERSION.fullmatch(version)) and ".." not in version


def home() -> Path:
    """The install root. The environment we run from knows it, so ``ZIRO_HOME`` (which names
    the settings and data home) never moves it; otherwise ``~/.ziro``, or ``ZIRO_HOME``."""
    prefix = Path(sys.prefix)
    if prefix.parent.name == "versions" and (prefix.parent.parent / "current").is_file():
        return prefix.parent.parent
    return resolve_user_root()


def versions_dir() -> Path:
    return home() / "versions"


def version_dir(version: str) -> Path:
    """The environment for ``version``. Raises on a name we would not create."""
    if not is_safe_version(version):
        raise ValueError(f"unsafe version name: {version!r}")
    return versions_dir() / version


def legacy_venv() -> Path:
    """The single pre-0.2.12 environment, if this install predates the pointer."""
    return home() / "venv"


def tools_dir() -> Path:
    """Where the installer-side uv lives. Never on the user's PATH."""
    return home() / "tools"


def bin_dir(env: Path) -> Path:
    """``Scripts`` on Windows, ``bin`` elsewhere.

    Prefers whichever one actually exists, because a Windows Python under Git
    Bash lays out ``Scripts`` while the shell around it looks POSIX. Falls back
    to the platform's own name so this answers correctly for an environment that
    has not been built yet, which is how the shims resolve their target.
    """
    native, other = ("Scripts", "bin") if _IS_WINDOWS else ("bin", "Scripts")
    if (env / native).is_dir():
        return env / native
    if (env / other).is_dir():
        return env / other
    return env / native


def exe(env: Path, name: str) -> Path:
    """Path of console script ``name`` inside environment ``env``."""
    return bin_dir(env) / (f"{name}.exe" if _IS_WINDOWS else name)


def python_exe(env: Path) -> Path:
    return exe(env, "python")


def is_usable(version: str) -> bool:
    """True when ``versions/<version>`` looks like a complete install: both the
    interpreter and the ``ziro`` entry point are there. Cheap on purpose — it
    runs on every pointer flip and rollback."""
    if not is_safe_version(version):
        return False
    env = versions_dir() / version
    return python_exe(env).exists() and exe(env, "ziro").exists()


def _read_pointer(name: str) -> str | None:
    try:
        value = (home() / name).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value if value and is_safe_version(value) else None


def _write_pointer(name: str, value: str) -> None:
    """Replace a pointer atomically, so a crash mid-write can never leave the
    install headless (an empty ``current`` would break every shim)."""
    target = home() / name
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(value, encoding="utf-8")
    from ziro.state.fileio import replace_file  # a shim reading the pointer right now would deny the replace

    replace_file(tmp, target)


def current_version() -> str | None:
    """The version the shims resolve to, or None on a legacy/absent install."""
    return _read_pointer("current")


def previous_version() -> str | None:
    return _read_pointer("previous")


def set_current(version: str) -> None:
    """Point the shims at ``version``, remembering the outgoing one for rollback.

    Call only after ``versions/<version>`` is complete and verified: this is the
    single instant at which the upgrade becomes visible.
    """
    if not is_usable(version):
        raise ValueError(f"refusing to point at an incomplete install: {version}")
    outgoing = current_version()
    if outgoing and outgoing != version:
        _write_pointer("previous", outgoing)
    _write_pointer("current", version)


def is_legacy_layout() -> bool:
    """True for an install made before the versioned layout: a bare ``venv`` and
    no pointer. Those shims hardcode the venv path and need rewriting once."""
    return current_version() is None and legacy_venv().is_dir()


def prune(keep: set[str]) -> list[str]:
    """Delete every environment except ``keep``. Returns what was removed.

    Best-effort by design: the environment we are running from cannot be deleted
    on Windows while its image is mapped, and a second session may hold another.
    A failure is left for the next upgrade rather than aborting this one.
    """
    removed: list[str] = []
    try:
        entries = sorted(p for p in versions_dir().iterdir() if p.is_dir())
    except OSError:
        return removed
    for env in entries:
        if env.name in keep or not is_safe_version(env.name):
            continue
        shutil.rmtree(env, ignore_errors=True)
        if not env.exists():
            removed.append(env.name)
    return removed


def shim_dir() -> Path:
    """Where the PATH shims live. Mirrors the installers' default, and honours
    the same ``ZIRO_BIN_DIR`` override."""
    override = os.environ.get("ZIRO_BIN_DIR")
    if override:
        return Path(override)
    if _IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData/Local")
        return Path(local) / "Programs" / "ziro" / "bin"
    return Path.home() / ".local" / "bin"


def shim_path(name: str) -> Path:
    return shim_dir() / (f"{name}.cmd" if _IS_WINDOWS else name)


def shim_body(name: str, install_home: Path | None = None) -> str:
    """The shim that resolves the live version at run time.

    It reads ``current`` on every invocation, so an upgrade never has to rewrite
    it — which matters more than it looks: both ``cmd.exe`` and ``sh`` read a
    script by byte offset as they execute it, and rewriting one mid-run makes
    the interpreter resume in the middle of whatever replaced it.
    """
    root = str(install_home or home())
    if _IS_WINDOWS:
        return (
            "@echo off\r\n"
            "setlocal\r\n"
            f'set "ZIRO_ROOT={root}"\r\n'
            'if not exist "%ZIRO_ROOT%\\current" goto :broken\r\n'
            'set /p ZIRO_VER=<"%ZIRO_ROOT%\\current"\r\n'
            f'set "ZIRO_EXE=%ZIRO_ROOT%\\versions\\%ZIRO_VER%\\Scripts\\{name}.exe"\r\n'
            'if not exist "%ZIRO_EXE%" goto :broken\r\n'
            '"%ZIRO_EXE%" %*\r\n'
            "endlocal & exit /b %errorlevel%\r\n"
            ":broken\r\n"
            "echo ziro is not installed correctly: no usable version under"
            ' "%ZIRO_ROOT%\\versions".>&2\r\n'
            "echo Reinstall with: iwr -useb https://ziro-agent.com/install.ps1 ^| iex>&2\r\n"
            "endlocal & exit /b 1\r\n"
        )
    return (
        "#!/bin/sh\n"
        f'ZIRO_ROOT="{root}"\n'
        'ZIRO_VER="$(cat "$ZIRO_ROOT/current" 2>/dev/null)"\n'
        f'ZIRO_EXE="$ZIRO_ROOT/versions/$ZIRO_VER/bin/{name}"\n'
        'if [ -z "$ZIRO_VER" ] || [ ! -x "$ZIRO_EXE" ]; then\n'
        '  echo "ziro is not installed correctly: no usable version under'
        ' $ZIRO_ROOT/versions" >&2\n'
        '  echo "Reinstall with: curl -fsSL https://ziro-agent.com/install.sh | bash" >&2\n'
        "  exit 1\n"
        "fi\n"
        'exec "$ZIRO_EXE" "$@"\n'
    )
