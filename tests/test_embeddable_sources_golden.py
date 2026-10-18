"""Golden pin for embeddable sources, recorded once from the pre-refactor tree."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

GOLDEN = Path(__file__).parent / "fixtures" / "embeddable_sources_golden.json"


@pytest.fixture
def hermetic(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    # A dev checkout otherwise resolves the workspace to the repo, pulling its AGENTS.md into the prompt.
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))


def _capture(profile, monkeypatch) -> dict[str, object]:
    import ziro.compaction.tokenizer as tok
    import ziro.graph.graph as graph_mod
    from ziro.tools.bootstrap import build_local_registry

    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    texts: list[str] = []
    nodes: list[Callable[..., object]] = []
    real_count, real_make = tok.count_tokens, graph_mod.make_agent_node

    def spy_count(messages, model):
        if isinstance(messages, str):
            texts.append(messages)
        return real_count(messages, model)

    def spy_make(*a, **k):
        nodes.append(real_make(*a, **k))
        return nodes[-1]

    monkeypatch.setattr(tok, "count_tokens", spy_count)
    monkeypatch.setattr(graph_mod, "make_agent_node", spy_make)
    store = InMemoryStore()
    registry = build_local_registry(store, profile=profile)
    graph_mod.build_graph(llm, store, MemorySaver(), registry=registry, profile=profile)
    base = list(texts)
    nodes[0](
        {"messages": [HumanMessage(content="hi")], "active_tools": []},
        {"configurable": {"thread_id": "golden", "user_id": "u1", "agent_id": profile.agent_id}},
    )
    system = next(m for m in llm.invoke.call_args[0][0] if isinstance(m, SystemMessage))
    return {
        "system_prompt": system.content,
        "compaction_base_prompt": base[0] if base else "",
        "bound_tool_names": [t.name for t in llm.bind_tools.call_args[0][0]],
    }


def _check(key: str, captured: dict[str, object]) -> None:
    if os.environ.get("ZIRO_RECORD_GOLDEN") == "1":
        data = json.loads(GOLDEN.read_text(encoding="utf-8")) if GOLDEN.exists() else {}
        data[key] = captured
        GOLDEN.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    assert captured == json.loads(GOLDEN.read_text(encoding="utf-8"))[key]


def test_golden_cli_default_profile(hermetic, monkeypatch):
    from ziro.core.agent_profiles import get_agent_profile

    _check("cli_default", _capture(get_agent_profile("default"), monkeypatch))


def test_golden_bare_create_agent(hermetic, monkeypatch):
    from ziro import create_agent
    from ziro.profiles.spec_profile import SpecProfile

    _check("sdk_bare", _capture(SpecProfile(create_agent()._spec), monkeypatch))
