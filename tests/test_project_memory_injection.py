from pathlib import Path

import pytest

import ziro.memory.project_memory as pm
from ziro.memory.models import MemoryConfig


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def test_render_block_helper(tmp_path: Path):
    from ziro.graph.nodes import _project_memory_block

    ws = tmp_path / "proj"
    ws.mkdir()
    pm.write_fact("uses-uv", "deps via uv", "body", workspace=ws)
    block = _project_memory_block(MemoryConfig(), str(ws), subagent=False)
    assert "Project memory" in block
    assert "- uses-uv — deps via uv" in block


def test_disabled_returns_empty(tmp_path: Path):
    from ziro.graph.nodes import _project_memory_block

    ws = tmp_path / "proj"
    ws.mkdir()
    pm.write_fact("x", "d", "b", workspace=ws)
    block = _project_memory_block(
        MemoryConfig(project_memory_enabled=False), str(ws), subagent=False
    )
    assert block == ""


def test_subagent_skips(tmp_path: Path):
    from ziro.graph.nodes import _project_memory_block

    ws = tmp_path / "proj"
    ws.mkdir()
    pm.write_fact("x", "d", "b", workspace=ws)
    assert _project_memory_block(MemoryConfig(), str(ws), subagent=True) == ""
