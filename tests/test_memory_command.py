from pathlib import Path

import pytest

import ziro.memory.project_memory as pm


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def test_memory_list_and_forget(tmp_path: Path):
    from app.commands.builtins import _memory_command_text  # pure text helper

    ws = tmp_path / "proj"
    ws.mkdir()
    pm.write_fact("a", "first", "b", workspace=ws)
    out = _memory_command_text("", ws)
    assert "- a — first" in out and "(layer 0)" in out
    out2 = _memory_command_text("forget a", ws)
    assert "forgot" in out2.lower()
    assert pm.read_facts(ws) == []
