"""``ziro upgrade`` — pip-upgrade the installed ``ziro`` dist from its release index.

Targets the same index the background update check uses (``ziro.core.update_check``),
so "an update is available" and "upgrade it" can never disagree on the source.
"""

from __future__ import annotations

import subprocess
import sys

from ziro.core.update_check import DIST, PYPI_HOST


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


def main() -> None:
    cmd = upgrade_argv()
    print("$ " + " ".join(cmd))
    try:
        code = subprocess.call(cmd)
    except OSError as exc:  # pip missing (e.g. a uv-tool install without pip)
        print(f"upgrade failed to launch pip: {exc}", file=sys.stderr)
        print("Try: uv tool upgrade ziro  (or reinstall via your installer).",
              file=sys.stderr)
        raise SystemExit(1) from exc
    raise SystemExit(code)
