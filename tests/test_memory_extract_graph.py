"""C4: memory_post wiring, the pre-compaction extraction hook, create_agent(extractor=)."""
from __future__ import annotations

import contextlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.compaction import node as node_mod
from ziro.compaction.models import CompactionConfig
from ziro.compaction.node import make_compaction_node
from ziro.llm.providers.openrouter import catalog as model_specs_mod
from ziro.memory.models import MemoryConfig, ModelRef
from ziro.memory.provider import MemoryDraft
from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


@pytest.fixture(autouse=True)
def _no_heavy_warmup(monkeypatch):
    from ziro.core.embeddings import EmbeddingsProvider

    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _char_count(messages, model):
    if isinstance(messages, str):
        return len(messages)
    return sum(len(m.content if isinstance(m.content, str) else str(m.content)) for m in messages)


def _char_request(system, schema_bytes, messages, model):
    return len(system) + (schema_bytes // 4) + _char_count(messages, model)


@pytest.fixture
def _char_tokens(monkeypatch):
    monkeypatch.setattr(node_mod, "count_tokens", _char_count)
    monkeypatch.setattr(node_mod, "count_request_tokens", _char_request)
    monkeypatch.setattr(model_specs_mod, "_CATALOG", {})


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


def test_graph_has_memory_post_not_reflect_memory():
    from ziro.graph.graph import build_graph

    profile = SpecProfile(AgentSpec(memory=MemoryConfig(extract=False)))
    graph = build_graph(_fake_llm(), InMemoryStore(), MemorySaver(), profile=profile)
    nodes = graph.get_graph().nodes
    assert "memory_post" in nodes and "reflect_memory" not in nodes
    # extract is off: the compaction node is the bare sync node, not the async wrapper
    compaction = graph.nodes["compaction"].bound
    assert compaction.func is not None


def test_graph_without_memory_has_no_memory_post():
    from ziro.graph.graph import build_graph

    profile = SpecProfile(AgentSpec(memory=MemoryConfig(enabled=False)))
    graph = build_graph(_fake_llm(), InMemoryStore(), MemorySaver(), profile=profile)
    assert "memory_post" not in graph.get_graph().nodes


def test_graph_with_extraction_wraps_compaction():
    from ziro.graph.graph import build_graph

    async def extractor(messages, index):
        return []

    spec = AgentSpec(memory=MemoryConfig(extract=True), extractor=extractor)
    graph = build_graph(_fake_llm(), InMemoryStore(), MemorySaver(), profile=SpecProfile(spec))
    compaction = graph.nodes["compaction"].bound
    assert compaction.func is None and compaction.afunc is not None
    assert graph.nodes["memory_post"] is not None


async def test_host_extractor_runs_after_turn(monkeypatch, tmp_path):
    from ziro import create_agent
    from ziro.memory.extract import drain_extractions

    store = InMemoryStore()
    monkeypatch.setattr(
        "ziro.runtime.runner.get_store", contextlib.contextmanager(lambda: (yield store))
    )
    calls: list[list[tuple[str, str]]] = []

    async def extractor(messages, index):
        calls.append([(m.type, str(m.content)) for m in messages])
        return [MemoryDraft("uses uv", "pkg manager", "Project uses uv.", "convention")]

    agent = create_agent(
        llm=_fake_llm(),
        memory=MemoryConfig(extract=True, extract_every_k=1),
        extractor=extractor,
        checkpointer=MemorySaver(),
        user="alice",
    )
    async with agent:
        assert await agent.achat("we use uv") == "pong"
        await drain_extractions()  # the drain points themselves are tested in test_memory_extract_drain
    assert calls == [[("human", "we use uv"), ("ai", "pong")]]
    items = [i for i in store.search(("memory",), limit=50) if i.value.get("source") == "extractor"]
    assert [i.value["content"] for i in items] == ["Project uses uv."]
    assert items[0].value["title"] == "uses uv"


async def test_default_agent_never_extracts_when_off(monkeypatch):
    from ziro import create_agent

    store = InMemoryStore()
    monkeypatch.setattr(
        "ziro.runtime.runner.get_store", contextlib.contextmanager(lambda: (yield store))
    )

    async def extractor(messages, index):
        raise AssertionError("extract is off")

    agent = create_agent(
        llm=_fake_llm(), memory=MemoryConfig(extract=False), extractor=extractor, checkpointer=MemorySaver(), user="alice"
    )
    async with agent:
        await agent.achat("hi")


def _spec(rows):
    out = []
    for i, (kind, text) in enumerate(rows):
        cls = HumanMessage if kind == "h" else AIMessage
        out.append(cls(content=text, id=str(i)))
    return out


async def test_pre_compaction_hook_gets_span_without_synthetic(_char_tokens):
    from ziro.memory.extract import wrap_compaction

    cfg = CompactionConfig(
        model_context_window=1000, reserved_output_tokens=0, schema_headroom_pct=0.0, keep_recent_min=2
    )
    bare = make_compaction_node(
        lambda existing, dropped: "s", cfg, model="m", window=1000, schema_bytes_fn=lambda a: 0
    )
    msgs = _spec([("h", "x" * 100), ("a", "x" * 100)] * 5)
    ctx = HumanMessage(
        content="<ziro-context>OLD SUMMARY</ziro-context>", id="ctx", additional_kwargs={"ziro_context": "full"}
    )
    msgs.insert(1, ctx)
    state = {"messages": msgs, "running_summary": ""}
    config = {"configurable": {"thread_id": "t"}}

    expected = bare(state, config)
    removed = {m.id for m in expected["messages"] if isinstance(m, RemoveMessage)}
    assert "ctx" in removed and expected["context_reset"] is True

    seen: list[list[str]] = []
    wrapped = wrap_compaction(bare, lambda dropped, cfg_: seen.append([str(m.id) for m in dropped]))
    out = await wrapped(state, config)

    assert out == expected
    assert seen == [[str(m.id) for m in msgs if m.id in removed and m.id != "ctx"]]
    assert wrapped.needs_compaction is bare.needs_compaction  # type: ignore[attr-defined]


async def test_pre_compaction_hook_silent_when_nothing_dropped(_char_tokens):
    from ziro.memory.extract import wrap_compaction

    cfg = CompactionConfig(model_context_window=10000, reserved_output_tokens=0, schema_headroom_pct=0.0)
    bare = make_compaction_node(None, cfg, model="m", window=10000, schema_bytes_fn=lambda a: 0)
    seen: list[object] = []
    out = await wrap_compaction(bare, lambda dropped, c: seen.append(dropped))(
        {"messages": _spec([("h", "tiny")])}, {}
    )
    assert out == {} and seen == []


async def test_drop_handler_schedules_and_children_skip():
    from ziro.memory.extract import drain_extractions, make_drop_handler, pending_extractions

    got: list[list[str]] = []

    async def extractor(messages, index):
        got.append([str(m.id) for m in messages])
        return []

    class _Provider:
        async def index(self, scopes, budget):
            from ziro.memory.provider import MemoryIndex

            return MemoryIndex([], "v")

    handler = make_drop_handler(
        extractor=extractor,
        provider=_Provider(),  # type: ignore[arg-type]
        cfg=MemoryConfig(extract=True),
        profile=SimpleNamespace(agent_id="a"),  # type: ignore[arg-type]
    )
    dropped = _spec([("h", "we use uv"), ("a", "ok")])
    handler(dropped, {"configurable": {"thread_id": "t", "user_id": "u"}})
    assert pending_extractions("t") == 1
    await drain_extractions()
    assert got == [["0", "1"]]

    handler(dropped, {"configurable": {"thread_id": "t", "user_id": "u", "subagent_depth": 1}})
    assert pending_extractions("t") == 0


def _recording_build(monkeypatch):
    built: list[tuple[str | None, str]] = []

    def fake(provider, *, model, **kwargs):
        built.append((provider, model))
        return MagicMock()

    monkeypatch.setattr("ziro.llm.registry.build_adapter", fake)
    return built


def test_extract_model_pair_resolution(monkeypatch):
    from ziro.graph.graph import _extraction_llm

    built = _recording_build(monkeypatch)
    profile = SimpleNamespace(provider="openrouter", model="m0", load_retry_config=lambda: None)

    _extraction_llm(profile, MemoryConfig(), "claude-x", "anthropic")
    ref = MemoryConfig(extract_model=ModelRef(model="openai/gpt-4o-mini"))
    _extraction_llm(profile, ref, "claude-x", "anthropic")
    ref = MemoryConfig(extract_model=ModelRef(provider="openai", model="gpt-4o-mini"))
    _extraction_llm(profile, ref, "claude-x", "anthropic")

    assert built == [
        ("anthropic", "claude-x"),
        ("openrouter", "openai/gpt-4o-mini"),
        ("openai", "gpt-4o-mini"),
    ]


def test_extract_model_unprefixed_unknown_model_keeps_active_provider(monkeypatch):
    from ziro.graph.graph import _extraction_llm

    built = _recording_build(monkeypatch)
    profile = SimpleNamespace(provider=None, model=None, load_retry_config=lambda: None)
    ref = MemoryConfig(extract_model=ModelRef(model="my-model"))
    _extraction_llm(profile, ref, None, "anthropic")
    assert built == [("anthropic", "my-model")]


def test_extraction_llm_asks_for_no_reasoning(monkeypatch):
    # With the default effort a reasoning model spends the whole reflect_max_tokens cap
    # thinking and returns an empty reply (observed on deepseek-v4.1-flash).
    from ziro.graph.graph import _extraction_llm

    seen: dict[str, object] = {}
    monkeypatch.setattr("ziro.llm.registry.build_adapter", lambda provider, *, model, **kw: seen.update(kw) or MagicMock())
    profile = SimpleNamespace(provider="openrouter", model="m0", load_retry_config=lambda: None)
    _extraction_llm(profile, MemoryConfig(), None, None)
    assert seen["reasoning_effort"] == "none" and seen["max_tokens"] == MemoryConfig().reflect_max_tokens
