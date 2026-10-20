from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.errors import GraphInterrupt

from ziro.hooks.cc import cc_failure_type
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

seen: list = []


def _rec(ctx):
    seen.append(dict(ctx.event_data))
    return HookDecision()


def _raises(ctx):
    raise RuntimeError("hook exploded")


class _Err(Exception):
    def __init__(self, code):
        super().__init__(f"http {code}")
        self.status_code = code


@pytest.mark.parametrize("code,kind", [(429, "rate_limit"), (529, "overloaded"), (401, "authentication_failed"),
                                       (400, "invalid_request"), (404, "model_not_found"), (503, "server_error"),
                                       (None, "unknown")])
def test_failure_type(code, kind):
    assert cc_failure_type(_Err(code) if code else RuntimeError("x")) == kind
    assert cc_failure_type(None, finish_reason="length") == "max_output_tokens"


def test_failure_type_overloaded_text_and_response_status():
    assert cc_failure_type(RuntimeError("Overloaded")) == "overloaded"
    exc = RuntimeError("x")
    exc.response = MagicMock(status_code=429)  # type: ignore[attr-defined]
    assert cc_failure_type(exc) == "rate_limit"
    assert cc_failure_type(None) == "unknown"


def _graph(monkeypatch, invoke, hook=f"{__name__}:_rec"):
    import ziro.graph.nodes as N
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    monkeypatch.setattr(N, "_RETURNED_FAILURE_BACKOFF_S", ())
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = invoke
    hooks = HooksConfig(hooks=[HookSpec(name="f", event=HookEvent.stop_failure, python=hook)])
    return build_graph(llm, InMemoryStore(), MemorySaver(), profile=SpecProfile(AgentSpec(hooks=hooks)))


def _cfg(tid):
    return {"configurable": {"thread_id": tid, "user_id": "u"}}


async def test_raised_failure_fires_and_reraises(monkeypatch):
    seen.clear()

    def boom(*a, **k):
        raise _Err(429)

    g = _graph(monkeypatch, boom)
    with pytest.raises(_Err):
        await g.ainvoke({"messages": [HumanMessage("hi")]}, _cfg("s1"))
    assert seen and seen[0]["error"] == "rate_limit" and seen[0]["last_assistant_message"] == "Error: http 429"


async def test_returned_failure_fires_with_fallback_text(monkeypatch):
    seen.clear()
    g = _graph(monkeypatch, lambda *a, **k: AIMessage("", response_metadata={"finish_reason": "length"}))
    await g.ainvoke({"messages": [HumanMessage("hi")]}, _cfg("s2"))
    assert seen[0]["error"] == "max_output_tokens" and seen[0]["last_assistant_message"]


async def test_error_text_is_redacted_and_capped(monkeypatch):
    seen.clear()
    secret = "sk-ant-" + "a" * 40

    def boom(*a, **k):
        raise RuntimeError(f"bad key {secret}")

    g = _graph(monkeypatch, boom)
    with pytest.raises(RuntimeError, match="bad key"):  # the original failure is untouched
        await g.ainvoke({"messages": [HumanMessage("hi")]}, _cfg("s3"))
    assert secret not in repr(seen)
    assert "redacted" in seen[0]["error_details"] and "redacted" in seen[0]["last_assistant_message"]

    seen.clear()

    def long(*a, **k):
        raise RuntimeError("x" * 5000)

    g = _graph(monkeypatch, long)
    with pytest.raises(RuntimeError):
        await g.ainvoke({"messages": [HumanMessage("hi")]}, _cfg("s4"))
    assert len(seen[0]["error_details"]) <= 2000 and len(seen[0]["last_assistant_message"]) <= 2100


async def test_returned_failure_details_redacted(monkeypatch):
    seen.clear()
    secret = "ghp_" + "b" * 30
    g = _graph(monkeypatch, lambda *a, **k: AIMessage("", response_metadata={"finish_reason": "error", "error": secret}))
    await g.ainvoke({"messages": [HumanMessage("hi")]}, _cfg("s5"))
    assert secret not in repr(seen) and seen[0]["error"] == "unknown"


async def test_hook_failure_never_masks_the_original_error(monkeypatch):
    def boom(*a, **k):
        raise _Err(503)

    g = _graph(monkeypatch, boom, hook=f"{__name__}:_raises")
    with pytest.raises(_Err):
        await g.ainvoke({"messages": [HumanMessage("hi")]}, _cfg("s6"))


def test_runner_raising_is_swallowed():
    import ziro.graph.nodes as N

    runner = MagicMock()
    runner.run.side_effect = RuntimeError("runner exploded")
    N._fire_stop_failure(runner, lambda ev, **kw: None, error="server_error", details="d", last="l")
    runner.run.assert_called_once()


async def test_failing_candidate_with_a_failover_left_does_not_fire(monkeypatch):
    seen.clear()

    def boom(*a, **k):
        raise _Err(503)

    g = _graph(monkeypatch, boom)
    cfg = {"configurable": {"thread_id": "s7", "user_id": "u", "model_candidate_final": False}}
    with pytest.raises(_Err):
        await g.ainvoke({"messages": [HumanMessage("hi")]}, cfg)
    assert seen == []
    cfg["configurable"]["model_candidate_final"] = True
    cfg["configurable"]["thread_id"] = "s8"
    with pytest.raises(_Err):
        await g.ainvoke({"messages": [HumanMessage("hi")]}, cfg)
    assert seen and seen[0]["error"] == "server_error"


async def test_graph_interrupt_does_not_fire(monkeypatch):
    seen.clear()

    def bubble(*a, **k):
        raise GraphInterrupt()

    g = _graph(monkeypatch, bubble)
    await g.ainvoke({"messages": [HumanMessage("hi")]}, _cfg("s7"))  # an interrupt pauses the run, not fails it
    assert seen == []
