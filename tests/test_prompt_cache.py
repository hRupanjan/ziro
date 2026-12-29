"""#208: which messages carry a Claude cache marker, the settings behind it, and the usage log."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
import yaml
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from loguru import logger

from ziro.llm.cache import (
    REQUEST_NOTE,
    breakpoints,
    cache_ttl,
    cache_usage,
    is_claude,
    marker,
    rejects_marker,
)

CALL = [{"name": "t", "args": {}, "id": "1"}]


def note(text: str = "[Time left: 3 of 50 min.]") -> HumanMessage:
    return HumanMessage(text, additional_kwargs={REQUEST_NOTE: True})


@pytest.mark.parametrize("cache, want", [
    ({}, "5m"), ({"enabled": True, "ttl": "1h"}, "1h"), ({"ttl": "2h"}, "5m"),
    ({"enabled": False}, None), ({"enabled": "false"}, None), ({"enabled": "true"}, None),
])
def test_cache_ttl(cache: dict[str, object], want: str | None) -> None:
    home = Path(os.environ["ZIRO_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "models.yaml").write_text(yaml.safe_dump({"cache": cache}))
    assert cache_ttl() == want


def test_is_claude() -> None:
    assert is_claude("anthropic/claude-x") and is_claude("~anthropic/claude-latest")
    for other in ("openai/gpt-x", "google/gemini-x", "qwen/qwen-x", "someone/anthropic-tune"):
        assert not is_claude(other)


def test_marker() -> None:
    assert marker("5m") == {"type": "ephemeral"}
    assert marker("1h") == {"type": "ephemeral", "ttl": "1h"}


def test_breakpoints_skip_the_request_note() -> None:
    msgs = [SystemMessage("s"), HumanMessage("h"), AIMessage("", tool_calls=CALL), ToolMessage("r", tool_call_id="1"), note()]
    assert breakpoints(msgs) == (0, 3)


def test_breakpoints_step_over_empty_content() -> None:
    empties: list[str | list[str | dict]] = ["", "  \n", [], [{"type": "text", "text": ""}]]
    for empty in empties:
        msgs: list[BaseMessage] = [SystemMessage("s"), HumanMessage("h"), AIMessage("", tool_calls=CALL),
                                   ToolMessage(empty, tool_call_id="1")]
        assert breakpoints(msgs) == (0, 1), empty


def test_breakpoints_without_system_or_with_system_only() -> None:
    assert breakpoints([HumanMessage("h")]) == (0,)
    assert breakpoints([SystemMessage("s")]) == (0,)
    assert breakpoints([]) == ()


@pytest.mark.parametrize("status, text, want", [
    (400, "messages.1.content.0.cache_control: Extra inputs are not permitted", True),
    (422, "content must be a string", True),
    (422, "[{'loc': ('body', 'messages', 0, 'content'), 'msg': 'Input should be a valid string'}]", True),
    (400, "prompt is too long", False),
    (500, "cache_control", False),
])
def test_rejects_marker(status: int, text: str, want: bool) -> None:
    exc = RuntimeError(text)
    setattr(exc, "status_code", status)
    assert rejects_marker(exc) is want


@pytest.mark.parametrize("details, want", [
    ({"cache_read": 5, "cache_creation": 7}, (5, 7)),
    ({"cache_read": 5, "cache_creation": 0, "ephemeral_5m_input_tokens": 7}, (5, 7)),
    ({"cache_read": 5, "cache_creation": 7, "ephemeral_5m_input_tokens": 7}, (5, 7)),
    ({"priority_cache_read": 5}, (5, 0)),
    ({"cache_read": None, "cache_creation": None}, (0, 0)),
])
def test_cache_usage_reads_every_shape(details: dict[str, int | None], want: tuple[int, int]) -> None:
    msg = AIMessage("x")
    setattr(msg, "usage_metadata", {"input_tokens": 9, "output_tokens": 1, "total_tokens": 10, "input_token_details": details})
    assert cache_usage(msg) == want
    assert cache_usage(AIMessage("x")) == (0, 0)


# --- the agent node ---


def _run_node(tmp_path: Path, messages: list[BaseMessage], window: tuple[float, float] | None = None,
              reply: BaseMessage | None = None) -> tuple[list[BaseMessage], dict]:
    """One agent-node call: (the messages it sent, the state update it returned)."""
    import ziro.graph.nodes as nodes_mod
    from tests.test_nodes import _make_config, _make_node

    node, llm = _make_node(nodes_mod, tmp_path)
    llm.invoke.return_value = reply or AIMessage("ok")
    config = _make_config()
    if window is not None:
        config["configurable"]["time_window"] = window
    out = node({"messages": messages, "active_tools": []}, config)
    return list(llm.invoke.call_args[0][0]), out


def test_tail_note_is_tagged_and_not_persisted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ZIRO_TIME_BUDGET", "3000")
    sent, out = _run_node(tmp_path, [HumanMessage("hi")], (time.monotonic(), 300.0))
    assert "of 5 min" in str(sent[-1].content) and sent[-1].additional_kwargs == {REQUEST_NOTE: True}
    assert out["messages"] and not any(REQUEST_NOTE in m.additional_kwargs for m in out["messages"])


def test_marked_blocks_reappear_in_the_next_request(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ZIRO_TIME_BUDGET", "3000")
    now = time.monotonic()
    msgs: list[BaseMessage] = [HumanMessage("go", id="h")]
    first, _ = _run_node(tmp_path, msgs, (now, 600.0))
    msgs += [AIMessage("", tool_calls=CALL, id="a"), ToolMessage("r", tool_call_id="1", id="t")]
    second, _ = _run_node(tmp_path, msgs, (now - 120, 600.0))  # two minutes later
    assert first[-1].additional_kwargs == second[-1].additional_kwargs == {REQUEST_NOTE: True}
    assert first[-1].content != second[-1].content
    assert len(breakpoints(first)) == 2
    for i in breakpoints(first):
        assert second[i].content == first[i].content


def test_cache_usage_is_logged(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        _run_node(tmp_path, [HumanMessage("hi")], reply=AIMessage("ok", usage_metadata={
            "input_tokens": 1200, "output_tokens": 1, "total_tokens": 1201,
            "input_token_details": {"cache_read": 900, "cache_creation": 100}}))
    finally:
        logger.remove(sink)
    assert "agent_turn cache_read=900 cache_write=100 input=1200" in "".join(lines)


def test_usage_logging_never_fails_a_turn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    reply = AIMessage("fine")
    setattr(reply, "usage_metadata", "garbage")
    _, out = _run_node(tmp_path, [HumanMessage("hi")], reply=reply)
    assert out["messages"][-1].content == "fine"
