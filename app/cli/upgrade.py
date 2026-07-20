"""``ziro upgrade`` — pip-upgrade the installed ``ziro`` dist from its release index.

Targets the same index the background update check uses (``ziro.core.update_check``),
so "an update is available" and "upgrade it" can never disagree on the source.
"""

from __future__ import annotations

import os
import subprocess
import sys

from ziro.core.update_check import DIST, PYPI_HOST

# Runs in a child interpreter: wait until nobody holds `exe` open for write (i.e.
# the `ziro.exe` that launched us has exited), then run pip. Windows locks a
# running image against writes, so pip's uninstall step fails with WinError 32
# when `ziro upgrade` is invoked through the console script.
_WAIT_THEN_PIP = """
import subprocess, sys, time
exe = sys.argv[1]
for _ in range(300):  # ~30s, then try anyway
    try:
        open(exe, "r+b").close()
        break
    except OSError:
        time.sleep(0.1)
code = subprocess.call(sys.argv[2:])
input("\\nUpgrade finished (exit %d). Press Enter to close." % code)
sys.exit(code)
"""


def upgrade_argv() -> list[str]:
    """The pip command that upgrades ziro in the CURRENT interpreter's environment."""
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade"]
    if "test.pypi" in PYPI_HOST:
        # test.pypi doesn't mirror third-party deps — resolve those from prod PyPI.
        cmd += [
            "--index-url", "https://test.pypi.org/simple/",
            "--extra-index-url", "https://pypi.org/simple/",
        ]
    cmd.append(DIST)
    return cmd


def _running_console_script() -> str | None:
    """Path of the ``ziro.exe`` launcher that started us, if that is how we ran."""
    argv0 = sys.argv[0] or ""
    return argv0 if argv0.lower().endswith(".exe") and os.path.exists(argv0) else None


def main() -> None:
    cmd = upgrade_argv()
    print("$ " + " ".join(cmd))
    exe = _running_console_script() if sys.platform == "win32" else None
    if exe:
        # Hand pip to a child that starts only once we have exited and released
        # ziro.exe; it keeps this console, so pip's output stays visible.
        subprocess.Popen([sys.executable, "-c", _WAIT_THEN_PIP, exe, *cmd])
        print("Upgrading after this process exits (pip output follows below).")
        raise SystemExit(0)
    try:
        code = subprocess.call(cmd)
    except OSError as exc:  # pip missing (e.g. a uv-tool install without pip)
        print(f"upgrade failed to launch pip: {exc}", file=sys.stderr)
        print("Try: uv tool upgrade ziro  (or reinstall via your installer).",
              file=sys.stderr)
        raise SystemExit(1) from exc
    raise SystemExit(code)
