"""Shared helpers for the plugin-monitor tests (and the F53 sandbox suites)."""

from __future__ import annotations

import asyncio
import os
import shlex
import sys
from pathlib import Path

import pytest

from ziro.core import trust
from ziro.plugins import discovery
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


@pytest.fixture(autouse=True)
def _no_command_rules(monkeypatch):
    """Monitor tests run as ``researcher``, whose command rules allow an unknown command (their ``python -c``) only
    in a sandbox. They pin the monitor mechanics; the rules are tested in ``test_command_rules.py``. Import it."""
    monkeypatch.setattr("ziro.permissions.commands.active_rules", lambda policy: None)


def _bash_or_skip() -> None:
    from ziro.tools.shell import _resolve_bash
    from ziro.tools.shell_models import ShellConfig
    try:
        _resolve_bash(ShellConfig())
    except RuntimeError:
        pytest.skip("no bash on this host")


def _py(code: str) -> str:
    return f"{shlex.quote(Path(sys.executable).as_posix())} -c {shlex.quote(code)}"


def _setup(tmp_path, monkeypatch, *, command: str, when: str = "always", trusted: bool = True) -> Path:
    monkeypatch.setattr("ziro.permissions.commands.active_rules", lambda policy: None)  # see _no_command_rules
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = tmp_path / "mon"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mon"}', encoding="utf-8")
    plugin = Plugin(id="local/mon", name="mon", source=PluginSource(kind="local", locator=str(d)),
                    components=[PluginComponent(kind="monitor", name="tick", path="monitors/monitors.json",
                                                payload={"config": {"name": "tick", "command": command, "when": when},
                                                         "origin": "monitors/monitors.json"})])
    reg = PluginRegistry(); reg.add(plugin)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    if trusted:
        trust.record_plugin_trust("local/mon", d)
    return d


def _alive(pid: int) -> bool:
    """Whether the process still exists (a zombie counts as alive)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _cfg(tmp_path, **kw: object) -> dict[str, object]:
    # An interactive session: the ``monitors`` key AND the explicit interactive
    # marker (``plugins_headless: False``, D66). The gate fails closed, so a
    # config without the marker starts nothing.
    # The agent is one that ALLOWS the shell: these tests pin the mechanics of
    # a monitor, not the policy (the policy has its own tests).
    return {
        "monitors": True,
        "plugins_headless": False,
        "thread_id": "t1",
        "workspace": str(tmp_path),
        "agent_id": "researcher",
        **kw,
    }


async def _wait(mgr, needle: str, timeout: float = 15.0) -> str:
    loop = asyncio.get_running_loop(); end = loop.time() + timeout; seen = ""
    while loop.time() < end:
        seen += mgr.drain_for_model("t1")
        if needle in seen:
            return seen
        await asyncio.sleep(0.2)
    return seen
