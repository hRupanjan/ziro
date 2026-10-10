from pathlib import Path

import pytest

import ziro.memory.project_memory as pm


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def test_memory_list_and_forget(tmp_path: Path):
    from ziro_cli.commands.builtins import _memory_command_text  # pure text helper

    ws = tmp_path / "proj"
    ws.mkdir()
    pm.write_fact("a", "first", "b", workspace=ws)
    out = _memory_command_text("", ws)
    assert "- a: first" in out and "(layer 0)" in out
    out2 = _memory_command_text("forget a", ws)
    assert "forgot" in out2.lower()
    assert pm.read_facts(ws) == []


def test_memory_is_interactive_only_in_chat_once():
    """Without interactive_only=True, chat_once's recognized-command branch
    (ziro_cli/cli/chat_once.py) never matches "/memory" and falls through to
    ``message = rest.strip()`` — i.e. a real LLM turn with the literal text
    "/memory" as the prompt, instead of the clean interactive-only rejection
    every other UI-only command (/mcp, /skills, /img, ...) gets."""
    import asyncio

    from ziro_cli.cli import chat_once

    result = asyncio.run(chat_once.run("u1", "/memory", "EXISTING_T"))
    assert result == {
        "error": "/memory is interactive-only (not supported in single-shot)",
        "thread_id": "EXISTING_T",
    }
