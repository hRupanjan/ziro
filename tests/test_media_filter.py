# tests/test_media_filter.py
from __future__ import annotations

import pytest
from langchain_core.messages import HumanMessage

from ziro.io import media_store
from ziro.io.media_filter import media_description, prepare_for_model
from ziro.llm import capabilities as caps


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setattr(media_store, "media_root", lambda: tmp_path / "media")
    caps.reset_rejections()


def _msg(kind="image", key=None, name="a.png"):
    key = key or media_store.put(b"BYTES", "." + name.rsplit(".", 1)[1], "t")
    return HumanMessage(content=[
        {"type": "text", "text": "look"},
        {"type": kind, "mime_type": "image/png", "ziro_media": key, "ziro_name": name, "ziro_bytes": 5},
    ])


def _mods(monkeypatch, mods):
    monkeypatch.setattr("ziro.io.media_filter.input_modalities", lambda m, p, t=None: mods)


def test_accepted_is_hydrated_without_ziro_keys(monkeypatch):
    _mods(monkeypatch, frozenset({"text", "image"}))
    out, sent, _ = prepare_for_model([_msg()], "m", "anthropic")
    block = out[0].content[1]
    assert block == {"type": "image", "mime_type": "image/png", "base64": "QllURVM="}
    assert sent == {"image"}


def test_text_only_model_gets_stub_and_state_unchanged(monkeypatch):
    _mods(monkeypatch, frozenset({"text"}))
    original = _msg()
    out, sent, _ = prepare_for_model([original], "m", "openai")
    assert out[0].content[1] == {"type": "text",
                                 "text": "[image a.png: png, 5 B, not sent: model has no image input.]"}
    assert sent == set()
    assert "ziro_media" in original.content[1]  # state copy untouched


def test_unknown_capability_is_permissive(monkeypatch):
    _mods(monkeypatch, None)
    out, sent, _ = prepare_for_model([_msg()], "m", "openrouter")
    assert out[0].content[1]["base64"] and sent == {"image"}


def test_missing_blob_stub(monkeypatch):
    _mods(monkeypatch, None)
    out, _, _ = prepare_for_model([_msg(key="t/" + "0" * 64 + ".png")], "m", "openai")
    assert out[0].content[1]["text"] == "[image a.png: png, 5 B, no longer available]"


def test_openrouter_video_becomes_video_url(monkeypatch):
    _mods(monkeypatch, frozenset({"text", "video"}))
    out, _, _ = prepare_for_model([_msg(kind="video", name="clip.mp4")], "m", "openrouter")
    assert out[0].content[1]["type"] == "video_url"
    assert out[0].content[1]["video_url"]["url"].startswith("data:image/png;base64,")


def test_video_elsewhere_is_stubbed(monkeypatch):
    _mods(monkeypatch, None)
    out, sent, _ = prepare_for_model([_msg(kind="video", name="clip.mp4")], "m", "openai")
    assert "not sent: this provider has no video input" in out[0].content[1]["text"]
    assert sent == set()


def test_plain_messages_pass_through_identically(monkeypatch):
    _mods(monkeypatch, None)
    m = HumanMessage(content="hi")
    out, _, _ = prepare_for_model([m], "m", None)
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
    assert caps.input_modalities("m", "openai", "t") == frozenset({"text", "audio", "video", "file"})
    # Remembered for this thread only: another thread still tries media.
    assert caps.input_modalities("m", "openai", "other") is None


def test_rejection_notice_not_repeated_within_a_turn(monkeypatch):
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    monkeypatch.setattr(caps, "_caps", lambda p: _UnknownCaps())
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = [_BadRequest("no images"), AIMessage(content="ok")]
    # model=None: nothing is remembered, so a later step of the turn rejects again.
    state = {"messages": [_msg()], "turn_notices": ["model rejected media; sent as text"]}
    out = _node(llm, model=None)(state, {"configurable": {"thread_id": "t"}})
    assert "turn_notices" not in out  # nothing new to add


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


def test_force_stub_ignores_capability(monkeypatch):
    _mods(monkeypatch, None)
    out, sent, _ = prepare_for_model([_msg()], "m", "openai", force_stub=True)
    assert out[0].content[1]["text"] == "[image a.png: png, 5 B, not sent: model rejected media.]"
    assert sent == set()


def test_file_block_gets_basename_filename(monkeypatch):
    _mods(monkeypatch, None)
    m = _msg(kind="file", name="docs/doc.pdf")
    out, _, _ = prepare_for_model([m], "m", "openai")
    assert out[0].content[1]["filename"] == "doc.pdf"
    assert not any(k.startswith("ziro_") for k in out[0].content[1])


def test_agent_node_retry_with_unknown_model_stubs(monkeypatch):
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    monkeypatch.setattr(caps, "_caps", lambda p: _UnknownCaps())
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = [_BadRequest("no images"), AIMessage(content="ok")]
    out = _node(llm, model=None)({"messages": [_msg()], "turn_notices": []}, {"configurable": {"thread_id": "t"}})
    second = llm.invoke.call_args_list[1].args[0][-1].content[1]
    assert "base64" not in second and "not sent" in second["text"]
    assert out["turn_notices"] == ["model rejected media; sent as text"]


def test_context_overflow_is_not_a_media_rejection(monkeypatch):
    from unittest.mock import MagicMock
    from langchain_core.exceptions import ContextOverflowError

    class _Overflow(ContextOverflowError):
        status_code = 400

    monkeypatch.setattr(caps, "_caps", lambda p: _UnknownCaps())
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = _Overflow("too long")
    with pytest.raises(_Overflow):
        _node(llm)({"messages": [_msg()], "turn_notices": []}, {"configurable": {"thread_id": "t"}})
    assert llm.invoke.call_count == 1


def _ai_ok():
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="ok")
    return llm


def test_current_turn_stub_notice_once_across_steps(monkeypatch):
    from langchain_core.messages import AIMessage
    _mods(monkeypatch, frozenset({"text"}))
    node = _node(_ai_ok())
    cfg = {"configurable": {"thread_id": "t"}}
    msgs = [_msg(name="shot.png")]
    out1 = node({"messages": msgs, "turn_notices": []}, cfg)
    assert out1["turn_notices"] == ["shot.png not sent: model has no image input"]
    out2 = node({"messages": msgs + [AIMessage(content="x")], "turn_notices": out1["turn_notices"]}, cfg)
    assert "turn_notices" not in out2


def test_history_image_stub_has_no_notice(monkeypatch):
    from langchain_core.messages import AIMessage
    _mods(monkeypatch, frozenset({"text"}))
    msgs = [_msg(name="old.png"), AIMessage(content="seen"), HumanMessage(content="next")]
    out = _node(_ai_ok())({"messages": msgs, "turn_notices": []}, {"configurable": {"thread_id": "t"}})
    assert "turn_notices" not in out


_LEGACY = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}


def _legacy_msg():
    return HumanMessage(content=[{"type": "text", "text": "x"}, dict(_LEGACY)])


def test_legacy_image_stubbed_on_text_only(monkeypatch):
    _mods(monkeypatch, frozenset({"text"}))
    out, sent, notes = prepare_for_model([_legacy_msg()], "m", "openai")
    assert out[0].content[1] == {"type": "text", "text": "[image (earlier attachment) not sent: model has no image input.]"}
    assert sent == set() and [i for i, _ in notes] == [0]


@pytest.mark.parametrize("mods", [frozenset({"text", "image"}), None])
def test_legacy_image_passes_through_and_counts_as_sent(monkeypatch, mods):
    _mods(monkeypatch, mods)
    out, sent, notes = prepare_for_model([_legacy_msg()], "m", "openai")
    assert out[0].content[1] == _LEGACY and sent == {"image"} and notes == []


def test_legacy_image_force_stub(monkeypatch):
    _mods(monkeypatch, None)
    out, sent, notes = prepare_for_model([_legacy_msg()], "m", "openai", force_stub=True)
    assert out[0].content[1]["type"] == "text" and sent == set() and notes == []
