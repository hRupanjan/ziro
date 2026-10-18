import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from ziro.memory.extract import (
    EXTRACT_PROMPT,
    extract_and_save,
    make_llm_extractor,
    unseen_messages,
)
from ziro.memory.models import MemoryConfig
from ziro.memory.provider import (
    Accepted,
    MemoryDraft,
    MemoryEntry,
    MemoryIndex,
    Rejected,
    Scope,
)

AGENT = Scope("agent", "default", "u", None)
USER = Scope("user", "u", "u", None)
SCOPES = [USER, AGENT]


class FakeLLM:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    async def ainvoke(self, prompt, config=None):
        self.prompts.append(prompt)
        return AIMessage(content=self.reply, usage_metadata={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5})


class FakeProvider:
    def __init__(self, result=None) -> None:
        self.saves: list[tuple[Scope, MemoryDraft, str]] = []
        self.result = result or Accepted("agent:1")
        self.index_calls = 0

    async def index(self, scopes, budget_tokens):
        self.index_calls += 1
        return MemoryIndex([MemoryEntry("agent:old", AGENT, "old", "already saved fact")], "v1")

    async def save(self, scope, draft, *, origin):
        self.saves.append((scope, draft, origin))
        return self.result


def _msgs():
    return [HumanMessage(content="we use uv", id="h1"), AIMessage(content="noted", id="a1")]


def test_unseen_after_cursor_skips_synthetic():
    h1 = HumanMessage(content="one", id="h1")
    a1 = AIMessage(content="r1", id="a1")
    ctx = HumanMessage(content="<ziro-context>", id="ctx", additional_kwargs={"ziro_context": "full"})
    h2 = HumanMessage(content="two", id="h2")
    a2 = AIMessage(content="r2", id="a2")
    assert unseen_messages([h1, a1, ctx, h2, a2], "a1") == [h2, a2]


def test_compacted_away_cursor_means_all_unseen():
    h1 = HumanMessage(content="one", id="h1")
    ctx = HumanMessage(content="x", id="c", additional_kwargs={"ziro_context": "full"})
    a1 = AIMessage(content="r1", id="a1")
    assert unseen_messages([h1, ctx, a1], "gone") == [h1, a1]
    assert unseen_messages([h1, ctx, a1], None) == [h1, a1]
    assert unseen_messages([h1, ctx, a1], "") == [h1, a1]


async def test_llm_extractor_parses_fenced_array():
    reply = '```json\n[{"title":"uses uv","description":"pkg manager","body":"Project uses uv.","type":"convention"}]\n```'
    llm = FakeLLM(reply)
    index = MemoryIndex([MemoryEntry("agent:old", AGENT, "old", "already saved fact")], "v1")
    drafts = await make_llm_extractor(llm)(_msgs(), index)
    assert drafts == [MemoryDraft(title="uses uv", description="pkg manager", body="Project uses uv.", type="convention")]
    assert "- agent:old: already saved fact" in llm.prompts[0]
    assert "Reply with only a JSON array" in llm.prompts[0]
    assert "User: we use uv" in llm.prompts[0]


@pytest.mark.parametrize("reply", ["sure!", json.dumps({"title": "x"}), '[{"title": "x"}]'])
async def test_llm_extractor_bad_output_raises(reply):
    index = MemoryIndex([], "v")
    with pytest.raises(ValueError):
        await make_llm_extractor(FakeLLM(reply))(_msgs(), index)


def test_prompt_has_no_em_dash():
    assert chr(0x2014) not in EXTRACT_PROMPT


async def test_invalid_drafts_never_saved():
    good = MemoryDraft("uses uv", "pkg manager", "Project uses uv.")
    secret = MemoryDraft("key", "a key", "AKIAIOSFODNN7EXAMPLE")
    long_title = MemoryDraft("x" * 81, "d", "body")
    provider = FakeProvider()

    async def extractor(messages, index):
        return [good, secret, long_title]

    saved = await extract_and_save(extractor, provider, SCOPES, _msgs(), MemoryConfig())
    assert saved == 1
    assert len(provider.saves) == 1
    scope, draft, origin = provider.saves[0]
    assert scope.kind == "agent" and draft == good and origin == "extractor"


async def test_extractor_failure_returns_zero():
    provider = FakeProvider()

    async def extractor(messages, index):
        raise RuntimeError("boom")

    assert await extract_and_save(extractor, provider, SCOPES, _msgs(), MemoryConfig()) == 0
    assert provider.saves == []


async def test_nothing_to_extract_skips_provider_and_llm():
    provider = FakeProvider()
    called = []

    async def extractor(messages, index):
        called.append(1)
        return []

    ctx = HumanMessage(content="x", additional_kwargs={"ziro_context": "full"})
    assert await extract_and_save(extractor, provider, SCOPES, [ctx], MemoryConfig()) == 0
    assert provider.index_calls == 0 and called == []


async def test_sync_host_extractor_supported():
    provider = FakeProvider()

    def extractor(messages, index):
        return [MemoryDraft("t", "d", "a durable fact")]

    assert await extract_and_save(extractor, provider, SCOPES, _msgs(), MemoryConfig()) == 1


async def test_non_list_result_is_a_failure():
    provider = FakeProvider()

    async def extractor(messages, index):
        return "oops"

    assert await extract_and_save(extractor, provider, SCOPES, _msgs(), MemoryConfig()) == 0
    assert provider.saves == []


async def test_provider_rejecting_extractor_origin():
    provider = FakeProvider(Rejected("no"))

    async def extractor(messages, index):
        return [MemoryDraft("t", "d", "a durable fact")]

    assert await extract_and_save(extractor, provider, SCOPES, _msgs(), MemoryConfig()) == 0
    assert len(provider.saves) == 1


async def test_no_agent_scope_saves_nothing():
    provider = FakeProvider()

    async def extractor(messages, index):
        return [MemoryDraft("t", "d", "a durable fact")]

    assert await extract_and_save(extractor, provider, [USER], _msgs(), MemoryConfig()) == 0
    assert provider.saves == []


async def test_empty_reply_is_reported_as_empty_not_as_bad_json():
    with pytest.raises(ValueError, match="empty"):
        await make_llm_extractor(FakeLLM(""))(_msgs(), MemoryIndex([], "v1"))


async def test_extractor_never_sees_tool_output_or_tool_calls():
    # File contents and tool results are re-derivable; feeding them in made the
    # extractor save repo facts (notes.md contents, a code bug) as memories.
    from langchain_core.messages import ToolMessage

    llm = FakeLLM("[]")
    msgs = [
        HumanMessage(content="what is in notes.md? we deploy on Thursdays", id="h1"),
        AIMessage(content="", id="a1", tool_calls=[{"name": "read_file", "args": {"path": "notes.md"}, "id": "c1"}]),
        ToolMessage(content="SECRET-FILE-BODY codename BLUEHERON", tool_call_id="c1", id="t1"),
        AIMessage(content="It lists the Q3 plan.", id="a2"),
    ]
    await make_llm_extractor(llm)(msgs, MemoryIndex([], "v1"))
    prompt = llm.prompts[0]
    assert "we deploy on Thursdays" in prompt and "It lists the Q3 plan." in prompt
    assert "BLUEHERON" not in prompt and "read_file" not in prompt


def test_prompt_keeps_only_what_the_user_stated():
    assert "the user stated" in EXTRACT_PROMPT
    assert "files" in EXTRACT_PROMPT and "tool output" in EXTRACT_PROMPT
