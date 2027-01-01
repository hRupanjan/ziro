"""Host facts for the frozen ``<env>`` block (F54). Every reader of the clock goes through ``_now``."""

from __future__ import annotations

import os
import platform
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from ziro.context.render import escape_env

if TYPE_CHECKING:
    from ziro.tools.shell_models import ShellConfig

WEEKDAYS: tuple[str, ...] = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_LOCALTIME: Path = Path("/etc/localtime")
_NOUNS = {"Working directory": "working directory", "Platform": "platform", "Shell": "shell",
          "Today's date": "date", "Timezone": "timezone"}
_UNAVAILABLE = ("unavailable", "unavailable")


def _iana_zone() -> ZoneInfo | None:
    try:
        return ZoneInfo(os.environ.get("TZ", "").lstrip(":"))
    except Exception:  # unset, a POSIX rule string (EST5EDT,M3.2.0,...) or junk
        return None


def _now() -> datetime:
    # Windows' C runtime reads TZ as a POSIX rule ("America/New_York" gave UTC+01:00), so apply a zone here
    zone = _iana_zone()
    return datetime.now(zone) if zone else datetime.now().astimezone()


def tz_name(now: datetime) -> str:
    tz = os.environ.get("TZ", "").lstrip(":")
    if tz:
        return tz if _iana_zone() else now.tzname() or "unknown"
    try:
        if _LOCALTIME.exists():
            target = os.path.realpath(_LOCALTIME)
            marker = "zoneinfo" + os.sep
            if marker in target:
                return target.split(marker, 1)[1]
    except OSError:
        pass
    return now.tzname() or "unknown"


def utc_offset(now: datetime) -> str:
    offset = now.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset else 0
    sign = "-" if minutes < 0 else "+"
    hours, mins = divmod(abs(minutes), 60)
    return f"{sign}{hours:02d}:{mins:02d}"


def resolve_shell(cfg: ShellConfig | None) -> tuple[str, str]:
    """(label, path) of the interpreter ``run_shell`` would use; never raises."""
    if cfg is None:
        return _UNAVAILABLE
    try:
        from ziro.tools import shell

        if cfg.interpreter == "bash":
            path = shell._resolve_bash(cfg)[0]
            # _resolve_bash falls back to /bin/bash unchecked on POSIX
            return ("bash", path) if shutil.which(path) else _UNAVAILABLE
        if cfg.shell_executable:
            return Path(cfg.shell_executable).stem, cfg.shell_executable
        if os.name == "nt":
            return "cmd", os.environ.get("COMSPEC", "cmd.exe")
        return "sh", shutil.which("sh") or "/bin/sh"
    except Exception:
        return _UNAVAILABLE


def os_release() -> str:
    """``platform.release()``, but Windows 11 (build 22000 and later) is ``11``: Python 3.11 says ``10``."""
    release = platform.release()
    if platform.system() == "Windows" and release == "10":  # a Server release is named differently
        build = platform.version().split(".")
        if len(build) > 2 and build[2].isdigit() and int(build[2]) >= 22000:
            return "11"
    return release


def _platform_line() -> str:
    system = platform.system()
    version = ".".join(re.findall(r"\d+", os_release())[:2])
    return f"{system.lower()} ({system} {version}, {platform.machine()})"


def _clock() -> tuple[str, str]:
    """(date, timezone) fields; a failing clock gives ``unavailable`` so turn 1 still freezes an ``<env>``."""
    try:
        now = _now()
        return f"{now:%Y-%m-%d} ({WEEKDAYS[now.weekday()]})", f"{tz_name(now)} (UTC{utc_offset(now)})"
    except Exception:
        return _UNAVAILABLE


def env_lines(workspace: str, shell_cfg: ShellConfig | None) -> str:
    date, zone = _clock()
    fields = (
        ("Working directory", workspace),
        ("Platform", _platform_line()),
        ("Shell", resolve_shell(shell_cfg)[0]),
        ("Today's date", date),
        ("Timezone", zone),
    )
    return "\n".join(f"{label}: {escape_env(value)}" for label, value in fields)


def _parse(text: str) -> dict[str, str]:
    return {label: value for label, _, value in (line.partition(": ") for line in text.splitlines())}


def env_change_note(old: str, new: str) -> str:
    before = _parse(old)
    return "\n".join(
        f"The {_NOUNS[label]} has changed. {label} is now {value}."
        for label, value in _parse(new).items()
        if label in _NOUNS and before.get(label) != value
    )
