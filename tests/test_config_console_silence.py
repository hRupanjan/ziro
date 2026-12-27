"""Config warnings never reach the console (local only, skipped in CI).

A broken config makes the lenient loaders warn on the ``ziro.config`` logger.
That must never print: loaders run on the graph thread, where a stderr write
once froze the TUI. Each case runs in a subprocess because pytest installs its
own log handlers, which would hide a leak through Python's last-resort stderr
handler. The subprocesses import the app stack, so these are slow and run only
on a developer machine (CI sets ``CI``).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    bool(os.getenv("CI")), reason="local only: spawns slow subprocesses that import the app"
)

SENTINEL = "PROBE_DONE"

_PROBE = f"""
import sys, threading
if sys.argv[1] == "tui":
    import ziro_cli.main
    ziro_cli.main._silence_console_logging()
from ziro.core import agent_profiles as ap
profiles = ap.all_agent_profiles()
ap.default_agent_id()
worker = threading.Thread(target=lambda: [p.load_agent_config() for p in profiles])
worker.start()
worker.join()
import ziro_cli.main, ziro.graph.graph  # importing the stack must not add a console handler
[p.load_agent_config() for p in profiles]
ap.all_agent_profiles()
print("{SENTINEL}")
"""


def _broken_project(root: Path) -> Path:
    agents = root / "proj" / ".ziro" / "agents"
    (agents / "default").mkdir(parents=True)
    (agents / "bad").mkdir()
    (agents / "default" / "settings.yaml").write_text("meta: [unclosed\n", encoding="utf-8")
    (agents / "bad" / "settings.yaml").write_text(
        "meta:\n  name: [x]\npersona:\n  intro: {a: 1}\n", encoding="utf-8"
    )
    (agents / "registry.yaml").write_text("- not a mapping\n", encoding="utf-8")
    return root / "proj"


def _run(tmp_path: Path, mode: str) -> subprocess.CompletedProcess[str]:
    project = _broken_project(tmp_path)
    env = {**os.environ, "ZIRO_TRUST_ALL": "1", "ZIRO_PROJECT": str(project), "ZIRO_HOME": str(tmp_path / "home")}
    return subprocess.run(
        [sys.executable, "-c", _PROBE, mode],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


def test_plain_process_prints_nothing(tmp_path: Path) -> None:
    proc = _run(tmp_path, "plain")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == SENTINEL
    assert proc.stderr == ""


def test_tui_routing_sends_warnings_to_log_file(tmp_path: Path) -> None:
    proc = _run(tmp_path, "tui")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == SENTINEL
    assert proc.stderr == ""
    logs = list((tmp_path / "home" / "projects").rglob("tui.log"))  # the data dir is in the home folder
    assert len(logs) == 1
    text = logs[0].read_text(encoding="utf-8")
    assert "ignoring invalid agents/bad/settings.yaml[meta].name" in text
    assert "ignoring registry.yaml: expected a mapping" in text
