import asyncio

from langchain_core.messages import AIMessage, HumanMessage

from ziro.memory.extract import drain_extractions, make_memory_post_node, pending_extractions
from ziro.memory.models import MemoryConfig
from ziro.memory.provider import Accepted, MemoryDraft, MemoryEntry, MemoryIndex

CONFIG = {"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "a"}}


class Profile:
    agent_id = "a"


class FakeProvider:
    def __init__(self) -> None:
        self.saves: list[tuple[str, MemoryDraft, str]] = []

    async def index(self, scopes, budget_tokens):
        return MemoryIndex([], "v")

    async def save(self, scope, draft, *, origin):
        self.saves.append((scope.kind, draft, origin))
        return Accepted("agent:1")


async def _reflect(state, config):
    return {"reflect_turn_count": (state.get("reflect_turn_count") or 0) + 1}


def _state(**extra):
    return {
        "messages": [HumanMessage(content="we use uv", id="h1"), AIMessage(content="noted", id="a1")],
        **extra,
    }


def _node(cfg, extractor, provider=None):
    provider = provider or FakeProvider()
    node = make_memory_post_node(_reflect, provider=provider, cfg=cfg, profile=Profile(), extractor=extractor)
    return node, provider


async def test_node_returns_before_extraction_finishes():
    gate = asyncio.Event()
    seen = []

    async def extractor(messages, index):
        seen.append([m.id for m in messages])
        await gate.wait()
        return [MemoryDraft("uses uv", "pkg manager", "Project uses uv.")]

    node, provider = _node(MemoryConfig(extract=True, extract_every_k=1), extractor)
    out = await node(_state(), CONFIG)
    assert out["extract_cursor"] == "a1"
    assert out["reflect_turn_count"] == 1
    assert pending_extractions("t") == 1 and provider.saves == []
    gate.set()
    await drain_extractions()
    assert seen == [["h1", "a1"]]
    assert [(kind, origin) for kind, _, origin in provider.saves] == [("agent", "extractor")]


async def test_extraction_every_k_turns():
    calls = []

    async def extractor(messages, index):
        calls.append(1)
        return []

    node, _ = _node(MemoryConfig(extract=True, extract_every_k=3), extractor)
    for count in (0, 1):
        out = await node(_state(reflect_turn_count=count), CONFIG)
        assert "extract_cursor" not in out
    assert pending_extractions("t") == 0
    out = await node(_state(reflect_turn_count=2), CONFIG)
    assert out["extract_cursor"] == "a1"
    await drain_extractions()
    assert calls == [1]


async def test_only_messages_after_the_cursor_are_extracted():
    seen = []

    async def extractor(messages, index):
        seen.append([m.id for m in messages])
        return []

    node, _ = _node(MemoryConfig(extract=True, extract_every_k=1), extractor)
    state = _state(extract_cursor="h1")
    await node(state, CONFIG)
    await drain_extractions()
    assert seen == [["a1"]]


async def test_nothing_unseen_schedules_nothing():
    async def extractor(messages, index):
        raise AssertionError("must not run")

    node, _ = _node(MemoryConfig(extract=True, extract_every_k=1), extractor)
    out = await node(_state(extract_cursor="a1"), CONFIG)
    assert "extract_cursor" not in out and pending_extractions("t") == 0


async def test_poisoned_span_advances_cursor():
    async def extractor(messages, index):
        raise ValueError("bad output")

    node, provider = _node(MemoryConfig(extract=True, extract_every_k=1), extractor)
    out = await node(_state(), CONFIG)
    assert out["extract_cursor"] == "a1"
    await drain_extractions()
    assert pending_extractions() == 0 and provider.saves == []


async def test_extract_off_by_default():
    async def extractor(messages, index):
        raise AssertionError("must not run")

    node, _ = _node(MemoryConfig(), extractor)
    out = await node(_state(), CONFIG)
    assert out == {"reflect_turn_count": 1} and pending_extractions() == 0


async def test_no_extractor_never_schedules():
    node, _ = _node(MemoryConfig(extract=True, extract_every_k=1), None)
    out = await node(_state(), CONFIG)
    assert out == {"reflect_turn_count": 1} and pending_extractions() == 0


async def test_child_does_not_extract():
    async def extractor(messages, index):
        raise AssertionError("must not run")

    node, _ = _node(MemoryConfig(extract=True, extract_every_k=1), extractor)
    config = {"configurable": {**CONFIG["configurable"], "subagent_depth": 1}}
    out = await node(_state(), config)
    assert "extract_cursor" not in out and pending_extractions() == 0


async def test_extraction_respects_the_write_scope_ceiling():
    async def extractor(messages, index):
        raise AssertionError("must not run")

    cfg = MemoryConfig(extract=True, extract_every_k=1, write_scopes=["user"])
    node, _ = _node(cfg, extractor)
    out = await node(_state(), CONFIG)
    assert "extract_cursor" not in out and pending_extractions() == 0
