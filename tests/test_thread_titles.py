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

    def load_compaction_config(self):
        from app.compaction.models import CompactionConfig

        return CompactionConfig()


def _seed(tid="u_default_aaaa0001"):
    from app.onboarding import threads_index as ti

    ti.record_turn(tid, "u", "default", "please help me plan my product launch week")
    return tid


def test_titles_a_fallback_thread(ws, monkeypatch):
    from app.core import thread_titles as tt
    from app.onboarding import threads_index as ti

    fake = _FakeAdapter(' "Product Launch Planning" ')
    monkeypatch.setattr(tt, "get_summary_llm", lambda cfg, model=None: fake)
    tid = _seed()
    asyncio.run(tt.maybe_title_thread(tid, _P(), "please help me plan", "sure, here is"))
    entry = ti.load_index()[tid]
    assert entry["title"] == "Product Launch Planning"
    assert entry["title_source"] == "llm" and fake.calls == 1


def test_skips_llm_titled_and_missing(ws, monkeypatch):
    from app.core import thread_titles as tt
    from app.onboarding import threads_index as ti

    fake = _FakeAdapter("New Name")
    monkeypatch.setattr(tt, "get_summary_llm", lambda cfg, model=None: fake)
    tid = _seed()
    ti.set_title(tid, "Fixed Title")
    asyncio.run(tt.maybe_title_thread(tid, _P(), "h", "r"))
    asyncio.run(tt.maybe_title_thread("missing_thread", _P(), "h", "r"))
    assert fake.calls == 0
    assert ti.load_index()[tid]["title"] == "Fixed Title"


def test_llm_failure_keeps_fallback(ws, monkeypatch):
    from app.core import thread_titles as tt
    from app.onboarding import threads_index as ti

    monkeypatch.setattr(tt, "get_summary_llm",
                        lambda cfg, model=None: _FakeAdapter(RuntimeError("boom")))
    tid = _seed()
    asyncio.run(tt.maybe_title_thread(tid, _P(), "h", "r"))  # must not raise
    assert ti.load_index()[tid]["title_source"] == "fallback"
