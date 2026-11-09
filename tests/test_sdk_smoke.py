"""F20 — `Ziro` facade smoke tests against a fake runner (no LLM / graph / torch).

`Ziro.__init__` does `from ziro.runtime.runner import TurnRunner`, so patching
`ziro.runtime.runner.TurnRunner` swaps in a fake the facade drives deterministically.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

import ziro.runtime.runner as runner_mod
from ziro.graph.approvals import ApprovalQueue
from ziro.runtime.runner import TurnResult


class _Profile:
    agent_id = "fake"


class _FakeGraph:
    """Minimal Pregel-like double: a compiled graph is a Runnable, and
    ``Ziro.graph`` only relies on its ``with_config`` (to pre-bind
    ``plugin_gate`` — final-review Finding 2), so that's all this fakes."""

    def __init__(self, config=None):
        self.config = config or {}

    def with_config(self, config):
        merged_configurable = {
            **self.config.get("configurable", {}),
            **config.get("configurable", {}),
        }
        return _FakeGraph({**self.config, **config, "configurable": merged_configurable})


class _FakeRunner:
    """Minimal stand-in for TurnRunner exercising every method Ziro calls."""

    def __init__(self, user, *, agent=None, thread_id=None, interactive=False,
                 model=None, reasoning_effort=None, events=None):
        self.user_id = user
        self.profile = _Profile()
        self.thread_id = thread_id or "t-fake"
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.graph = _FakeGraph()  # sentinel "compiled graph"
        self.queue = ApprovalQueue()
        self.opened = 0
        self.closed = 0
        self._store = object()
        self._registry = object()

    @asynccontextmanager
    async def session(self):
        self.opened += 1
        try:
            yield self
        finally:
            self.closed += 1

    def make_human(self, text, attach):
        # No outside_media parameter on purpose: the SDK must not pass it (an
        # embedder's message may come from someone other than the local user).
        return (("human", text), attach or [])

    async def run_turn(self, human, *, renderer, on_event=None):
        if on_event is not None:
            on_event({"type": "token", "chunk": "hi"})
            on_event({"type": "state", "values": {}})
        return TurnResult(
            thread_id=self.thread_id, agent_id=self.profile.agent_id,
            reply="stub reply", guardrail_blocked=False, guardrail_reason=None,
            guardrail_category=None, interrupted=False, interrupts=[], raw={},
        )

    async def switch_agent(self, agent_id):
        self.profile = _Profile()

    async def switch_model(self, model, **_kw):
        self.model = model

    def switch_thread(self, thread_id):
        self.thread_id = thread_id

    def _build_llm(self):
        return object()


@pytest.fixture
def Z(monkeypatch):
    monkeypatch.setattr(runner_mod, "TurnRunner", _FakeRunner)
    from ziro import Ziro
    return Ziro


def test_sync_chat(Z) -> None:
    with Z(user="t") as a:
        assert a.chat("hi") == "stub reply"
        assert a.agent_id == "fake"
        assert a.thread_id == "t-fake"


def test_sync_turn_contract(Z) -> None:
    with Z(user="t") as a:
        result = a.turn("hi")
        j = result.to_json()
        assert j["reply"] == "stub reply"
        assert set(j) == {
            "thread_id", "agent_id", "reply", "guardrail_blocked",
            "guardrail_reason", "guardrail_category", "interrupted", "interrupts",
            "recursion_limited", "notices",
        }


def test_sync_stream_yields_then_stops(Z) -> None:
    with Z(user="t") as a:
        events = list(a.stream("hi"))
    assert events == [{"type": "token", "chunk": "hi"}, {"type": "state", "values": {}}]


def test_async_chat(Z) -> None:
    import asyncio

    async def _run():
        async with Z(user="t") as a:
            assert await a.achat("hi") == "stub reply"
            return [e async for e in a.astream("hi")]

    got = asyncio.run(_run())
    assert got[0]["type"] == "token"


def test_graph_property_opens_and_returns(Z) -> None:
    """final-review Finding 2: ``.graph`` must pre-bind ``plugin_gate`` (via
    ``with_config``), so it can no longer be the identical runner-owned graph
    object — it's a bound copy carrying the resolved gate."""
    a = Z(user="t")
    try:
        g = a.graph  # auto-opens
        assert isinstance(g, type(a._runner.graph))
        assert g is not a._runner.graph  # pre-bound copy, not the shared runner graph
        # _Profile predates plugin-config (no load_plugin_config) → gate degrades to None.
        assert g.config["configurable"]["plugin_gate"] is None
    finally:
        a.close()


def test_close_is_idempotent(Z) -> None:
    a = Z(user="t").open()
    a.close()
    a.close()  # no raise


def test_capabilities_handle_lists(Z) -> None:
    with Z(user="t") as a:
        # capabilities.list() is registry-declared ids (no session/profile needed).
        assert set(a.capabilities.list()) == {
            "guardrails-local", "voice-local", "shell", "webfetch", "fs_write"
        }


def test_flavour_is_stub(Z) -> None:
    with Z(user="t") as a:
        with pytest.raises(NotImplementedError):
            a.use_flavour("x")


def test_flavour_and_provider_ctor_stubs(Z) -> None:
    with pytest.raises(NotImplementedError):
        Z(user="t", flavour="research")
    with pytest.raises(NotImplementedError):
        Z(user="t", provider="anthropic")


def test_session_opens_once(Z) -> None:
    a = Z(user="t").open()
    a.open()  # second open is a no-op
    runner = a._runner
    a.close()
    assert runner.opened == 1
    assert runner.closed == 1


def test_sdk_requests_include_root_prompt(Z) -> None:
    from ziro import Agent
    from ziro.graph.interrupts import InterruptKind, InterruptRequest

    a = Agent(user="t")
    try:
        runner = a._runner
        assert runner is not None
        queue = runner.queue
        detach = queue.attach_consumer()
        queue.push(
            InterruptRequest(kind=InterruptKind.PLAN_APPROVAL, reason="root prompt"),
            scope="turn:t1",
        )
        reqs = a.requests()
        assert len(reqs) == 1
        assert reqs[0].seq == 1
        assert reqs[0].depth == 0
        assert reqs[0].lineage == ()
        assert reqs[0].req.reason == "root prompt"
        detach()
    finally:
        a.close()


def test_sdk_poll_and_answer(Z) -> None:
    from ziro import Agent
    from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse

    a = Agent(user="t")
    try:
        runner = a._runner
        assert runner is not None
        queue = runner.queue
        detach = queue.attach_consumer()
        future = queue.push(
            InterruptRequest(
                kind=InterruptKind.PLAN_APPROVAL, reason="p",
                options=["approve", "reject"], default_action="deny",
            ),
            scope="turn:t1",
        )
        reqs = a.requests()
        assert len(reqs) == 1
        assert a.answer(reqs[0].seq, InterruptResponse(action="approve", source="human")) is True
        assert future.result().action == "approve"
        assert a.requests() == []
        detach()
    finally:
        a.close()
