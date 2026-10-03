# tests/test_media_filter.py
from __future__ import annotations

import pytest
from langchain_core.messages import HumanMessage

from ziro.io import media_store
from ziro.io.media_filter import media_description, prepare_for_model
from ziro.llm import capabilities as caps


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setattr(media_store, "DATA_DIR", tmp_path)
    caps.reset_rejections()


def _msg(kind="image", key=None, name="a.png"):
    key = key or media_store.put(b"BYTES", "." + name.rsplit(".", 1)[1], "t")
    return HumanMessage(content=[
        {"type": "text", "text": "look"},
        {"type": kind, "mime_type": "image/png", "ziro_media": key, "ziro_name": name, "ziro_bytes": 5},
    ])


def _mods(monkeypatch, mods):
    monkeypatch.setattr("ziro.io.media_filter.input_modalities", lambda m, p: mods)


def test_accepted_is_hydrated_without_ziro_keys(monkeypatch):
    _mods(monkeypatch, frozenset({"text", "image"}))
    out, sent = prepare_for_model([_msg()], "m", "anthropic")
    block = out[0].content[1]
    assert block == {"type": "image", "mime_type": "image/png", "base64": "QllURVM="}
    assert sent == {"image"}


def test_text_only_model_gets_stub_and_state_unchanged(monkeypatch):
    _mods(monkeypatch, frozenset({"text"}))
    original = _msg()
    out, sent = prepare_for_model([original], "m", "openai")
    assert out[0].content[1] == {"type": "text",
                                 "text": "[image a.png: png, 5 B, not sent: model has no image input.]"}
    assert sent == set()
    assert "ziro_media" in original.content[1]  # state copy untouched


def test_unknown_capability_is_permissive(monkeypatch):
    _mods(monkeypatch, None)
    out, sent = prepare_for_model([_msg()], "m", "openrouter")
    assert out[0].content[1]["base64"] and sent == {"image"}


def test_missing_blob_stub(monkeypatch):
    _mods(monkeypatch, None)
    out, _ = prepare_for_model([_msg(key="t/" + "0" * 64 + ".png")], "m", "openai")
    assert out[0].content[1]["text"] == "[image a.png: png, 5 B, no longer available]"


def test_openrouter_video_becomes_video_url(monkeypatch):
    _mods(monkeypatch, frozenset({"text", "video"}))
    out, _ = prepare_for_model([_msg(kind="video", name="clip.mp4")], "m", "openrouter")
    assert out[0].content[1]["type"] == "video_url"
    assert out[0].content[1]["video_url"]["url"].startswith("data:image/png;base64,")


def test_video_elsewhere_is_stubbed(monkeypatch):
    _mods(monkeypatch, None)
    out, sent = prepare_for_model([_msg(kind="video", name="clip.mp4")], "m", "openai")
    assert "not sent: this provider has no video input" in out[0].content[1]["text"]
    assert sent == set()


def test_plain_messages_pass_through_identically(monkeypatch):
    _mods(monkeypatch, None)
    m = HumanMessage(content="hi")
    out, _ = prepare_for_model([m], "m", None)
    assert out[0] is m


def test_media_description():
    assert media_description(_msg().content) == "[image a.png: png, 5 B]"


def _node(llm, model="m", provider="openai"):
    from ziro.graph.nodes import make_agent_node
    from ziro.spec import AgentSpec
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.tools.registry import ToolRegistry
    from langgraph.store.memory import InMemoryStore
    return make_agent_node(llm, ToolRegistry(), [], [], InMemoryStore(),
                           profile=SpecProfile(AgentSpec(name="t", system_prompt="s")),
                           model=model, provider=provider)


class _BadRequest(Exception):
    status_code = 400


class _UnknownCaps:
    def input_modalities(self, model):
        return None


def test_agent_node_retries_stubbed_on_400(monkeypatch):
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    # Real facade (so mark_rejected takes effect), provider source says "unknown".
    monkeypatch.setattr(caps, "_caps", lambda p: _UnknownCaps())
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = [_BadRequest("no images"), AIMessage(content="ok")]
    out = _node(llm)({"messages": [_msg()], "turn_notices": []}, {"configurable": {"thread_id": "t"}})
    second = llm.invoke.call_args_list[1].args[0][-1].content[1]
    assert second["type"] == "text" and "not sent" in second["text"]
    assert out["turn_notices"] == ["model rejected media; sent as text"]
    assert caps.input_modalities("m", "openai") == frozenset({"text", "audio", "video", "file"})


def test_agent_node_400_without_media_raises(monkeypatch):
    from unittest.mock import MagicMock
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = _BadRequest("bad")
    with pytest.raises(_BadRequest):
        _node(llm)({"messages": [HumanMessage(content="hi")], "turn_notices": []},
                   {"configurable": {"thread_id": "t"}})


def test_summarizer_transcript_mentions_media():
    from ziro.compaction.summarizer import _render_transcript
    assert "[image a.png: png, 5 B]" in _render_transcript([_msg()])
