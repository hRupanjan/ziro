"""LLM thread-title generation (spec §6) — stubbed adapter, no network."""
from __future__ import annotations

import asyncio

import pytest


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    return tmp_path


class _FakeAdapter:
    def __init__(self, text):
        self._text = text
        self.calls = 0

    async def ainvoke(self, _prompt):
        self.calls += 1
        if isinstance(self._text, Exception):
            raise self._text
        from langchain_core.messages import AIMessage

        return AIMessage(content=self._text)


class _P:
    model = None
    provider = None

    def load_compaction_config(self):
        from ziro.compaction.models import CompactionConfig

        return CompactionConfig()


def _seed(tid="u_default_aaaa0001"):
    from ziro_cli.onboarding import threads_index as ti

    ti.record_turn(tid, "u", "default", "please help me plan my product launch week")
    return tid


def test_titles_a_fallback_thread(ws, monkeypatch):
    from ziro.core import thread_titles as tt
    from ziro_cli.onboarding import threads_index as ti

    fake = _FakeAdapter(' "Product Launch Planning" ')
    monkeypatch.setattr(tt, "get_summary_llm", lambda cfg, model=None, **_kw: fake)
    tid = _seed()
    asyncio.run(tt.maybe_title_thread(tid, _P(), "please help me plan", "sure, here is"))
    entry = ti.load_index()[tid]
    assert entry["title"] == "Product Launch Planning"
    assert entry["title_source"] == "llm" and fake.calls == 1


def test_skips_llm_titled_and_missing(ws, monkeypatch):
    from ziro.core import thread_titles as tt
    from ziro_cli.onboarding import threads_index as ti

    fake = _FakeAdapter("New Name")
    monkeypatch.setattr(tt, "get_summary_llm", lambda cfg, model=None, **_kw: fake)
    tid = _seed()
    ti.set_title(tid, "Fixed Title")
    asyncio.run(tt.maybe_title_thread(tid, _P(), "h", "r"))
    asyncio.run(tt.maybe_title_thread("missing_thread", _P(), "h", "r"))
    assert fake.calls == 0
    assert ti.load_index()[tid]["title"] == "Fixed Title"


def test_llm_failure_keeps_fallback(ws, monkeypatch):
    from ziro.core import thread_titles as tt
    from ziro_cli.onboarding import threads_index as ti

    monkeypatch.setattr(tt, "get_summary_llm",
                        lambda cfg, model=None, **_kw: _FakeAdapter(RuntimeError("boom")))
    tid = _seed()
    asyncio.run(tt.maybe_title_thread(tid, _P(), "h", "r"))  # must not raise
    assert ti.load_index()[tid]["title_source"] == "fallback"


def test_run_turn_spawns_titling_interactive_only(ws, monkeypatch):
    """Interactive run_turn schedules titling; headless doesn't."""
    import asyncio

    from langchain_core.messages import AIMessage, HumanMessage

    from ziro.runtime import runner as runner_mod
    from ziro.runtime.runner import TurnRunner
    from ziro.graph.interrupts import InterruptResponse
    from tests.test_tui_snapshots import _FakeProfile

    spawned: list[str] = []
    pair: list[tuple] = []

    async def fake_title(thread_id, profile, human_text, reply_text, **kw):
        spawned.append(thread_id)
        pair.append((kw["provider"], kw["model"]))

    monkeypatch.setattr(runner_mod, "maybe_title_thread", fake_title, raising=False)

    async def fake_invoke(self, _input, _sink):
        return {"messages": [AIMessage(content="hi")]}

    monkeypatch.setattr(TurnRunner, "_invoke", fake_invoke, raising=True)

    async def drive(interactive):
        r = TurnRunner.__new__(TurnRunner)
        r.user_id, r.thread_id = "u1", "u1_default_deadbeef"
        from ziro.graph.approvals import ApprovalQueue
        r.queue = ApprovalQueue()
        r.profile = _FakeProfile(agent_id="default")
        r.interactive = interactive
        r._config = {"configurable": {}}
        r.flavour = None
        r.active_provider, r.active_model = "openai", "gpt-4o-mini"
        await r.run_turn(HumanMessage(content="hello"),
                         renderer=lambda req: InterruptResponse(action="deny", source="auto"))
        await asyncio.sleep(0)  # let the fire-and-forget task run

    asyncio.run(drive(True))
    assert spawned == ["u1_default_deadbeef"] and pair == [("openai", "gpt-4o-mini")]
    spawned.clear()
    asyncio.run(drive(False))
    assert spawned == []
