# tests/test_at_refs_integration.py
"""A real TurnRunner turn with a fake LLM: @refs reach the first model call."""
from __future__ import annotations

import base64
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture(autouse=True)
def _sandbox(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("hello world\n")
    (ws / "shot.png").write_bytes(_PNG)
    monkeypatch.setenv("ZIRO_WORKSPACE", str(ws))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    # Graph build constructs a real compaction summary client for the provider;
    # it needs a key to exist but never calls out (CI has no provider keys).
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    import ziro.fs.tools as fst
    from ziro.io import media_store, references
    monkeypatch.setattr(fst, "WORKSPACE_ROOT", ws)
    monkeypatch.setattr(references, "WORKSPACE_ROOT", ws)
    monkeypatch.setattr(media_store, "media_root", lambda: tmp_path / "data" / "media")
    from ziro.core.embeddings import EmbeddingsProvider
    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="done")
    return llm


async def _turn(text, model):
    from ziro.graph.interrupts import render_non_interactive
    from ziro.runtime.runner import TurnRunner
    llm = _llm()
    runner = TurnRunner("alice", agent=None, thread_id=None, interactive=False,
                        profile=SpecProfile(AgentSpec(name="t", system_prompt="s")),
                        model=model,  # explicit model carries its provider (provider_of_model)
                        llm=llm, store=InMemoryStore(), checkpointer=MemorySaver())
    async with runner.session():
        human, _ = runner.make_human(text, None)
        res = await runner.run_turn(human, renderer=render_non_interactive)
    return llm.invoke.call_args_list[0].args[0], res


async def test_text_ref_is_pre_read_before_first_model_call():
    sent, res = await _turn("summarize @README.md", "claude-sonnet-5-5")
    assert any("hello world" in str(m.content) for m in sent)
    assert "attached: README.md" in res.notices


async def test_image_on_text_only_model_is_stubbed():
    sent, res = await _turn("what is @shot.png", "gpt-3.5-turbo")
    blocks = [b for m in sent if isinstance(m.content, list) for b in m.content]
    assert any(b.get("type") == "text" and "not sent: model has no image input" in b.get("text", "")
               for b in blocks)
    assert not any("base64" in str(b) for b in blocks)
    assert not any(b.get("type") in ("image", "image_url", "video_url", "file", "audio") for b in blocks)
