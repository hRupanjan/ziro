"""Shared helpers for the PR 8 LSP tests (fake server only, never a real one)."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

FAKE = Path(__file__).parent / "fixtures" / "lsp" / "fake_lsp_server.py"


@pytest.fixture(autouse=True)
def _lsp_isolated_home(tmp_path, monkeypatch):
    """Plugin data dirs and user config resolve under a tmp ZIRO_HOME. A manager built on the main thread installs
    a process-global SIGTERM/SIGHUP handler that outlives the test: put the handlers (and the installed flag)
    back afterwards."""
    import signal

    from ziro.lsp import process

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    saved = {n: signal.getsignal(getattr(signal, n)) for n in ("SIGTERM", "SIGHUP") if hasattr(signal, n)}
    installed = process._signals_installed
    yield
    for name, handler in saved.items():
        try:
            signal.signal(getattr(signal, name), handler)
        except (ValueError, OSError, TypeError):  # not the main thread, or a handler Python cannot set
            pass
    process._signals_installed = installed


def fake_spec(tmp_path: Path, *, mode: str = "", **cfg: object):
    """A spec that runs the fake server with ``sys.executable``.

    Built directly, not through ``build_spec``: that refuses a command outside the plugin tree
    (the fake lives in ``tests/``), and the policy is not what these tests exercise."""
    from ziro.lsp.config import LspServerConfig, LspServerSpec

    raw: dict[str, object] = {
        "command": sys.executable, "args": [str(FAKE)], "extensionToLanguage": {".py": "python"},
        "env": {"FAKE_LSP_MODE": mode, "FAKE_LSP_LOG": str(tmp_path / "fake.log")}, **cfg}
    config = LspServerConfig.model_validate(raw)
    return LspServerSpec(
        plugin_id="local/mp", name="fake", label="mp:fake", command=sys.executable,
        argv=(sys.executable, *config.args), env=tuple(sorted(config.env.items())), workspace=tmp_path.resolve(),
        languages=tuple((ext.lower(), lang) for ext, lang in config.extension_to_language.items()), config=config)


def read_log(tmp_path: Path) -> list[dict]:
    path = tmp_path / "fake.log"
    if not path.is_file():
        return []
    out: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:  # the fake is mid-write of its last line: the caller polls again
            continue
    return out


async def until(pred: Callable[[], bool], timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.02)


def readable_registry():
    """A registry whose agent can read files (`build_local_registry` registers `fs:read_file` then)."""
    from langchain_core.tools import tool

    from ziro.tools.registry import ToolRegistry

    @tool
    def read_file(path: str) -> str:
        """Read a file."""
        return ""

    reg = ToolRegistry()
    reg.register(read_file, "fs")
    return reg
