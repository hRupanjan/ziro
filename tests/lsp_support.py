"""Shared helpers for the PR 8 LSP tests (fake server only, never a real one)."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

FAKE = Path(__file__).parent / "fixtures" / "lsp" / "fake_lsp_server.py"


@pytest.fixture(autouse=True)
def _lsp_isolated_home(tmp_path, monkeypatch):
    """Plugin data dirs and user config resolve under a tmp ZIRO_HOME."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))


def fake_spec(tmp_path: Path, *, mode: str = "", **cfg: object):
    from ziro.plugins.models import Plugin

    # dynamic import: ziro.lsp.config lands in Task 4 and mypy must stay green until then
    build_spec = importlib.import_module("ziro.lsp.config").build_spec

    plug = tmp_path / "_plug"
    plug.mkdir(exist_ok=True)
    raw: dict[str, object] = {
        "command": sys.executable, "args": [str(FAKE)], "extensionToLanguage": {".py": "python"},
        "env": {"FAKE_LSP_MODE": mode, "FAKE_LSP_LOG": str(tmp_path / "fake.log")}, **cfg}
    plugin = Plugin(id="local/mp", name="mp", origin="marketplace")
    spec, notes = build_spec(plugin, plug, "fake", raw, workspace=tmp_path)
    assert spec is not None and not spec.missing, notes
    return spec


def read_log(tmp_path: Path) -> list[dict]:
    path = tmp_path / "fake.log"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def until(pred: Callable[[], bool], timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.02)
