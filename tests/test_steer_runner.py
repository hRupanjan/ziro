"""F58 Task 4: the runner hands a turn's steer source to the graph and reports the
steer tokens its state says were delivered.

The runner owns two things no front-end can do for it: stamping ``steer_source``
on the run config of the turns that start interactively (``run_turn`` and the
cut-off resume), and reading the thread's ``steers_delivered`` channel once the
graph task has fully unwound, so a checkpoint committed while a stopped turn
unwinds is not missed (a missed token would restore a delivered steer and run it
twice).

Offline: a fake profile (``tests.test_runner._make_runner``) and a stub graph on
``runner.graph``, so no real LLM, graph or network is involved.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from tests.test_runner import _make_runner
from ziro.queue.session import SessionQueue


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    """``run_turn`` writes the threads index and the turn marker; keep both off the checkout."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


class _RecorderGraph:
    """A stub graph that records each call's ``configurable`` and returns canned state."""

    def __init__(
        self, *, delivered: list[str] | None = None, fail: BaseException | None = None,
        block: bool = False,
    ) -> None:
        self.configs: list[dict] = []
        self.delivered = list(delivered or [])
        self.fail = fail
        self.block = block
        self.entered = asyncio.Event()
        self.state_reads = 0

    async def ainvoke(self, invoke_input, config=None, durability=None):
        self.configs.append(dict(config["configurable"]))
        self.entered.set()
        if self.block:
            await asyncio.Event().wait()  # the turn runs until the test cancels it
        if self.fail is not None:
            raise self.fail
        return {"messages": [AIMessage(content="done")]}

    async def aget_state(self, config):
        self.state_reads += 1
        return SimpleNamespace(values={"steers_delivered": list(self.delivered)})


async def _run(runner, text: str = "hi"):
    return await runner.run_turn(HumanMessage(content=text), renderer=lambda req: None)


async def test_run_turn_passes_steer_source(monkeypatch):
    r = _make_runner(monkeypatch)
    handle = SessionQueue().begin_turn()
    r.steer_source = handle
    r.graph = _RecorderGraph()

    await _run(r)

    [conf] = r.graph.configs
    assert conf["steer_source"] is handle


async def test_cut_off_resume_passes_steer_source(monkeypatch):
    r = _make_runner(monkeypatch)
    handle = SessionQueue().begin_turn()
    r.steer_source = handle
    r.graph = _RecorderGraph()

    async def _cut_off(*args, **kwargs):
        return "continue"

    monkeypatch.setattr("ziro.runtime.turns.offer_cut_off", _cut_off)

    res = await r.resume_pending(renderer=lambda req: None)

    assert res is not None and res.reply == "done"
    [conf] = r.graph.configs
    assert conf["steer_source"] is handle


async def test_headless_runner_has_no_steer_source(monkeypatch):
    r = _make_runner(monkeypatch)  # interactive=False: -p, a queue job, a worker
    assert r.steer_source is None
    r.graph = _RecorderGraph()

    await _run(r)

    assert "steer_source" not in r.graph.configs[0]


async def test_none_steer_source_pops_a_stale_key(monkeypatch):
    """A handle left on the shared config by an earlier turn never rides the next one."""
    r = _make_runner(monkeypatch)
    r._config["configurable"]["steer_source"] = SessionQueue().begin_turn()
    r.steer_source = None
    r.graph = _RecorderGraph()

    await _run(r)

    assert "steer_source" not in r.graph.configs[0]
    assert "steer_source" not in r._config["configurable"]


async def test_side_question_has_no_steer_source(monkeypatch):
    """``/side`` is not a turn: its request never carries a steer source."""
    r = _make_runner(monkeypatch)
    r.steer_source = SessionQueue().begin_turn()
    r._stamp_steer_source()  # as an interactive turn leaves the shared config
    assert "steer_source" in r._config["configurable"]
    r._checkpointer = object()  # side_question only needs a built session
    r.spawn_ctx = SimpleNamespace(llm=object())
    r._registry = object()
    seen: list[dict] = []

    async def _side(*args, **kwargs):
        seen.append(dict(kwargs["config"]["configurable"]))
        return "side answer"

    monkeypatch.setattr("ziro.runtime.side.side_question", _side)

    assert await r.side_question("q", []) == "side answer"
    [conf] = seen
    assert "steer_source" not in conf


async def test_delivered_tokens_after_failed_turn(monkeypatch):
    r = _make_runner(monkeypatch)
    r.graph = _RecorderGraph(delivered=["tok-failed"], fail=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        await _run(r)

    assert r.last_delivered_tokens == {"tok-failed"}


async def test_tokens_read_after_cancelled_turn_unwinds(monkeypatch):
    r = _make_runner(monkeypatch)
    r.graph = _RecorderGraph(delivered=["tok-stopped"], block=True)

    task = asyncio.create_task(_run(r))
    await r.graph.entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert r.graph.state_reads >= 1
    assert r.last_delivered_tokens == {"tok-stopped"}


async def test_tokens_reset_each_turn(monkeypatch):
    r = _make_runner(monkeypatch)
    r.graph = _RecorderGraph(delivered=["tok-one"])

    await _run(r)
    assert r.last_delivered_tokens == {"tok-one"}

    r.graph.delivered = ["tok-two"]
    await _run(r)
    assert r.last_delivered_tokens == {"tok-two"}
