"""F58 — ``Agent.steer`` on the SDK, driven against a fake runner.

No LLM, graph or torch: ``Agent.__init__`` resolves ``ziro.runtime.runner.TurnRunner``
lazily, so patching it swaps in a double whose ``run_turn`` body stands in for the
graph. That body is what "the running turn" does: it can call ``agent.steer`` (as an
embedder would), take the steers through ``runner.steer_source`` and record the
tokens it delivered, exactly as ``agent_node`` does.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from collections.abc import Awaitable, Callable

import pytest

import ziro.runtime.runner as runner_mod
from ziro.graph.approvals import ApprovalQueue
from ziro.runtime.runner import TurnResult

#: What one fake turn does: (runner, on_event) -> None, awaited inside ``run_turn``.
TurnBody = Callable[["_FakeRunner", Callable[[dict], None] | None], Awaitable[None]]


class _Profile:
    agent_id = "fake"


class _FakeGraph:
    """Enough of a compiled graph for ``Agent.graph`` (it only needs ``with_config``)."""

    def __init__(self, config=None):
        self.config = config or {}

    def with_config(self, config):
        merged = {
            **self.config.get("configurable", {}),
            **config.get("configurable", {}),
        }
        return _FakeGraph({**self.config, **config, "configurable": merged})


class _FakeRunner:
    """Minimal stand-in for ``TurnRunner`` exercising what ``Agent`` calls."""

    def __init__(self, user, *, agent=None, thread_id=None, interactive=False,
                 model=None, reasoning_effort=None, events=None):
        self.user_id = user
        self.profile = _Profile()
        self.thread_id = thread_id or "t-fake"
        self.graph = _FakeGraph()
        self.queue = ApprovalQueue()
        # The F58 seam: the agent sets this before the turn and clears it after.
        self.steer_source = None
        self.last_delivered_tokens: set[str] = set()
        self.body: TurnBody | None = None
        self.opened = 0
        self.closed = 0

    @asynccontextmanager
    async def session(self):
        self.opened += 1
        try:
            yield self
        finally:
            self.closed += 1

    def make_human(self, text, attach):
        return (("human", text), attach or [])

    async def run_turn(self, human, *, renderer, on_event=None):
        if self.body is not None:
            await self.body(self, on_event)
        return TurnResult(
            thread_id=self.thread_id, agent_id=self.profile.agent_id, reply="ok"
        )

    async def read_delivered_tokens(self) -> set[str]:
        return set(self.last_delivered_tokens)


@pytest.fixture
def make_agent(monkeypatch):
    """Build ``Agent`` instances over ``_FakeRunner``; close them at teardown."""
    monkeypatch.setattr(runner_mod, "TurnRunner", _FakeRunner)
    from ziro import Agent

    created: list[Agent] = []

    def build() -> Agent:
        agent = Agent(user="t")
        created.append(agent)
        return agent

    yield build
    for agent in created:
        agent.close()


def test_steer_while_running_is_delivered(make_agent):
    """A steer put during the turn reaches it and is not reported as undelivered."""
    agent = make_agent()
    runner = agent._runner
    assert isinstance(runner, _FakeRunner)
    delivered: list[str] = []

    async def body(runner: _FakeRunner, on_event) -> None:
        assert runner.steer_source is not None
        assert agent.steer("also add a docstring to every function") is True
        steers = runner.steer_source.take()
        delivered.extend(steer.text for steer in steers)
        runner.last_delivered_tokens = {steer.token for steer in steers}

    runner.body = body
    result = agent.turn("create calc.py with add/sub/mul/div, one at a time")

    assert delivered == ["also add a docstring to every function"]
    assert result.undelivered_steers == []
    assert runner.steer_source is None  # reset after the turn
    assert agent._steer_queue.count() == 0
    assert agent.steer("between turns") is False


def test_steer_during_astream_is_delivered(make_agent):
    """A steer put while the consumer drains the stream reaches the running turn."""
    agent = make_agent()
    runner = agent._runner
    assert isinstance(runner, _FakeRunner)
    gates: list[asyncio.Event] = []
    delivered: list[str] = []

    async def body(runner: _FakeRunner, on_event) -> None:
        assert on_event is not None
        gates.append(asyncio.Event())
        on_event({"type": "token", "chunk": "working"})
        await gates[0].wait()
        assert runner.steer_source is not None
        steers = runner.steer_source.take()
        delivered.extend(steer.text for steer in steers)
        runner.last_delivered_tokens = {steer.token for steer in steers}
        on_event({"type": "token", "chunk": "done"})

    runner.body = body

    async def drive() -> list[dict]:
        events: list[dict] = []
        stream = agent.astream("create calc.py with add/sub/mul/div, one at a time")
        events.append(await stream.__anext__())  # "working"
        assert agent.steer("also add a docstring to every function") is True
        gates[0].set()
        async for event in stream:
            events.append(event)
        return events

    events = asyncio.run(drive())

    assert [e["chunk"] for e in events if e["type"] == "token"] == ["working", "done"]
    assert delivered == ["also add a docstring to every function"]
    assert all(e["type"] != "undelivered_steers" for e in events)
    assert runner.steer_source is None
    assert agent.steer("between turns") is False


def test_astream_reports_undelivered_steers_last(make_agent):
    """A steer that arrived too late comes back as one final event, after the tokens."""
    agent = make_agent()
    runner = agent._runner
    assert isinstance(runner, _FakeRunner)

    async def body(runner: _FakeRunner, on_event) -> None:
        assert on_event is not None
        on_event({"type": "token", "chunk": "working"})
        # The last model call already started: nothing takes the steer again.
        assert agent.steer("also add a docstring") is True

    runner.body = body

    async def drive() -> list[dict]:
        return [event async for event in agent.astream("create calc.py")]

    events = asyncio.run(drive())

    assert events[-1] == {
        "type": "undelivered_steers",
        "steers": ["also add a docstring"],
    }
    assert [e["chunk"] for e in events[:-1] if e["type"] == "token"] == ["working"]
    assert agent._steer_queue.count() == 0
    assert runner.steer_source is None


def test_abandoned_astream_still_settles(make_agent):
    """A stream its consumer abandons while the turn fails still closes the handle."""
    agent = make_agent()
    runner = agent._runner
    assert isinstance(runner, _FakeRunner)

    async def body(runner: _FakeRunner, on_event) -> None:
        assert on_event is not None
        on_event({"type": "token", "chunk": "working"})
        assert agent.steer("too late") is True
        raise RuntimeError("boom")

    runner.body = body

    async def drive() -> None:
        stream = agent.astream("create calc.py")
        await stream.__anext__()  # the first token, then the turn raises
        await stream.aclose()     # abandoning the stream must still settle the handle

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(drive())
    assert runner.steer_source is None
    assert agent.steer("between turns") is False


def test_fully_read_astream_logs_no_drop(make_agent):
    """A stream read to its end hands a late steer back as the final event; it
    does not also log it as dropped."""
    from loguru import logger

    agent = make_agent()
    runner = agent._runner
    assert isinstance(runner, _FakeRunner)

    async def body(runner: _FakeRunner, on_event) -> None:
        assert on_event is not None
        on_event({"type": "token", "chunk": "working"})
        assert agent.steer("too late") is True

    runner.body = body

    async def drive() -> list[dict]:
        return [event async for event in agent.astream("create calc.py")]

    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        events = asyncio.run(drive())
    finally:
        logger.remove(sink)
    assert events[-1] == {"type": "undelivered_steers", "steers": ["too late"]}
    assert not any("dropped" in m for m in messages), messages


def test_steers_dropped_by_an_abandoned_astream_are_logged(make_agent):
    """A stream abandoned before its final event cannot hand a late steer back:
    the drop is logged rather than silent."""
    from loguru import logger

    agent = make_agent()
    runner = agent._runner
    assert isinstance(runner, _FakeRunner)

    async def body(runner: _FakeRunner, on_event) -> None:
        assert on_event is not None
        on_event({"type": "token", "chunk": "working"})
        assert agent.steer("too late") is True

    runner.body = body

    async def drive() -> None:
        stream = agent.astream("create calc.py")
        await stream.__anext__()
        await stream.aclose()

    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        asyncio.run(drive())
    finally:
        logger.remove(sink)
    assert any("1 steer(s)" in m and "stream ended" in m for m in messages), messages
    assert runner.steer_source is None


def test_steer_when_idle_returns_false(make_agent):
    """No turn is running: ``steer`` reports False and queues nothing."""
    agent = make_agent()
    assert agent.steer("before any turn") is False
    assert agent._steer_queue.count() == 0

    assert agent.turn("hi").undelivered_steers == []
    assert agent.steer("between turns") is False
    assert agent._steer_queue.count() == 0


def test_late_steer_in_undelivered_steers(make_agent):
    """A steer the turn never took is removed at turn end and handed back."""
    agent = make_agent()
    runner = agent._runner
    assert isinstance(runner, _FakeRunner)

    async def body(runner: _FakeRunner, on_event) -> None:
        # Queued while the turn runs, after its last chance to take one.
        assert agent.steer("also add a docstring") is True

    runner.body = body
    result = agent.turn("create calc.py with add/sub/mul/div")

    assert result.undelivered_steers == ["also add a docstring"]
    assert agent._steer_queue.count() == 0
    assert runner.steer_source is None
    assert agent.steer("between turns") is False


def test_late_steer_in_chat_is_logged_not_silent(make_agent):
    """`chat` returns only the reply: a late steer cannot be handed back, so the
    drop is logged rather than silent."""
    from loguru import logger

    agent = make_agent()
    runner = agent._runner
    assert isinstance(runner, _FakeRunner)

    async def body(runner: _FakeRunner, on_event) -> None:
        assert agent.steer("too late") is True

    runner.body = body
    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        agent.chat("create calc.py")
    finally:
        logger.remove(sink)
    assert any("1 steer(s)" in m and "dropped" in m for m in messages)
    assert agent._steer_queue.count() == 0


def test_steers_dropped_by_a_raising_turn_are_logged(make_agent):
    """A turn that raises cannot hand its steers back: the drop is logged, and
    the turn's own exception still propagates unchanged."""
    from loguru import logger

    agent = make_agent()
    runner = agent._runner
    assert isinstance(runner, _FakeRunner)

    async def body(runner: _FakeRunner, on_event) -> None:
        assert agent.steer("use the staging DB") is True
        assert agent.steer("and log it") is True
        raise RuntimeError("provider down")

    runner.body = body
    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        with pytest.raises(RuntimeError, match="provider down"):
            agent.turn("query the DB")
    finally:
        logger.remove(sink)
    assert any("2 steer(s)" in m and "dropped" in m for m in messages), messages
    assert agent._steer_queue.count() == 0
    assert runner.steer_source is None

