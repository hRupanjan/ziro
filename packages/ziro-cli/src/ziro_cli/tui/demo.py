"""Deterministic, torch-free demo app for `textual serve` + Playwright peeking.

    python -m ziro_cli.tui.demo            # run in this terminal
    textual serve "python -m ziro_cli.tui.demo"   # serve for the browser
    python -m ziro_cli.tui.demo --real     # serve the actual engine (needs keys; slow)

The ScriptedRunner emits canned stream events on a timeline so the browser shows a
realistic, populated UI with no LLM, network, or torch import.
"""
from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from collections.abc import Callable
from typing import TYPE_CHECKING

from ziro_cli.tui.app import ZiroTUI

if TYPE_CHECKING:
    from ziro.runtime.runner import TurnResult


@dataclass
class _DemoProfile:
    agent_id: str = "researcher"
    name: str | None = "Researcher"
    model: str | None = None
    description: str = "factual research aide"
    enabled: bool = True
    voice_enabled: bool = False

    def load_voice_config(self):
        from ziro.voice.models import VoiceConfig
        return VoiceConfig(enabled=self.voice_enabled)

    def load_compaction_config(self):
        from ziro.compaction.models import CompactionConfig
        return CompactionConfig(
            model_context_window=10000, reserved_output_tokens=1000,
            schema_headroom_pct=0.05, trigger_pct=0.75,
        )


class _DemoHuman:
    def __init__(self, text: str) -> None:
        self.content = text


class _DemoChunk:
    type = "AIMessageChunk"
    def __init__(self, *, content="", reasoning=""):
        self.content = content
        self.additional_kwargs = {"reasoning_content": reasoning} if reasoning else {}


class _DemoMsg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


_DEMO_AGENT = {"langgraph_node": "agent"}


@dataclass
class ScriptedRunner:
    """Stand-in TurnRunner that scripts a populated turn (tokens, todos, usage)."""
    profile: _DemoProfile = field(default_factory=_DemoProfile)
    thread_id: str = "demo-thread"
    active_model: str = "anthropic/claude-x"
    active_provider: str | None = None
    reasoning_effort: str | None = "medium"
    runs: list[_DemoHuman] = field(default_factory=list)

    def startup_status(self) -> dict[str, object]:
        return {"build_ready": True, "model_ready": True, "mcp_connecting": 0,
                "mcp_connected": 0, "mcp_error": 0,
                "mcp_total": 0, "mcp_done": True, "ready": True}

    def make_human(
        self, text: str, attach: list[str] | None, *, outside_media: bool = False
    ) -> tuple[_DemoHuman, list[str]]:
        return _DemoHuman(text), []

    async def run_turn(self, human: _DemoHuman, *, renderer: object,
                       on_event: "Callable[[dict], None] | None" = None) -> "TurnResult":
        from ziro.runtime.runner import TurnResult
        self.runs.append(human)
        if on_event is not None:
            for r in ("The user is asking about ", "the loader experience, ",
                      "let me check the widget code…"):
                on_event({"type": "token", "chunk": (_DemoChunk(reasoning=r), _DEMO_AGENT)})
                await asyncio.sleep(0.15)
            ai = _DemoMsg(type="ai", id="m1", tool_calls=[
                {"id": "c1", "name": "search_rag", "args": {"query": "loader"}}])
            base_state = {
                "todos": [
                    {"content": "Search the corpus", "status": "done"},
                    {"content": "Summarize findings", "status": "in_progress"},
                    {"content": "Draft reply", "status": "pending"},
                ],
                "active_tools": ["rag:search_rag", "webfetch:web_fetch"],
            }
            on_event({"type": "state", "values": {**base_state, "messages": [ai],
                                                  "usage": {"total_tokens": 6200}}})
            await asyncio.sleep(0.2)
            tm = _DemoMsg(type="tool", id="m2", tool_call_id="c1", name="search_rag",
                          status="success", content="12 passages found")
            on_event({"type": "state", "values": {**base_state, "messages": [ai, tm],
                                                  "usage": {"total_tokens": 6600}}})
            await asyncio.sleep(0.2)
            for tok in ("Here ", "is ", "what ", "I ", "found, ", "with ", "sources."):
                on_event({"type": "token", "chunk": (_DemoChunk(content=tok), _DEMO_AGENT)})
                await asyncio.sleep(0.12)
        return TurnResult(thread_id=self.thread_id, agent_id="researcher",
                          reply="Here is what I found, with sources.")

    async def get_state_messages(self) -> list[object]:
        return []

    def reset_langfuse(self) -> None: ...


def build_demo_app() -> ZiroTUI:
    return ZiroTUI(ScriptedRunner(), initial_theme="ziro")  # type: ignore[arg-type]


def main() -> None:
    if "--real" in sys.argv:
        from ziro_cli.main import main as real_main  # lazy: pulls the graph stack
        real_main()
        return
    build_demo_app().run()


if __name__ == "__main__":
    main()
