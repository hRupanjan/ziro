"""Extraction LLM calls are traced as their own run, carrying the turn's callbacks
and Langfuse session/user metadata (the turn's own trace is closed by then)."""
from langchain_core.callbacks import AsyncCallbackManager, BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage

from ziro.memory.extract import (
    drain_extractions,
    extract_and_save,
    make_llm_extractor,
    schedule_extraction,
    trace_config,
)
from ziro.memory.models import MemoryConfig
from ziro.memory.provider import Accepted, MemoryIndex, Scope

AGENT = Scope("agent", "default", "u", None)


class Handler(BaseCallbackHandler):
    pass


class RecordingLLM:
    def __init__(self) -> None:
        self.configs: list[object] = []

    async def ainvoke(self, prompt, config=None):
        self.configs.append(config)
        return AIMessage(content="[]")


class Provider:
    async def index(self, scopes, budget_tokens):
        return MemoryIndex([], "v1")

    async def save(self, scope, draft, *, origin):
        return Accepted("agent:1")


def _turn_config(callbacks):
    return {
        "callbacks": callbacks,
        "metadata": {"langfuse_session_id": "t1", "langfuse_user_id": "alice", "langgraph_node": "memory_post"},
        "configurable": {"thread_id": "t1"},
    }


def test_trace_config_takes_handlers_and_langfuse_metadata_only():
    h = Handler()
    manager = AsyncCallbackManager(handlers=[h], inheritable_handlers=[h], parent_run_id=None)
    for callbacks in ([h], manager):
        cfg = trace_config(_turn_config(callbacks))
        assert cfg["callbacks"] == [h]  # handlers, never the turn's (closed) parent run
        assert cfg["metadata"] == {"langfuse_session_id": "t1", "langfuse_user_id": "alice"}
        assert cfg["run_name"] == "memory_extraction"
    assert trace_config({"configurable": {}}) is None  # untraced turn stays untraced


async def test_scheduled_extraction_passes_the_trace_to_the_llm():
    h = Handler()
    llm = RecordingLLM()
    msgs = [HumanMessage(content="we use uv", id="h1"), AIMessage(content="noted", id="a1")]
    schedule_extraction(
        "t1",
        extract_and_save(make_llm_extractor(llm), Provider(), [AGENT], msgs, MemoryConfig()),
        trace=trace_config(_turn_config([h])),
    )
    await drain_extractions("t1")
    assert len(llm.configs) == 1
    sent = llm.configs[0]
    assert sent["callbacks"] == [h] and sent["metadata"]["langfuse_session_id"] == "t1"


async def test_unscheduled_extractor_call_is_untraced():
    llm = RecordingLLM()
    await make_llm_extractor(llm)([HumanMessage(content="x", id="h1")], MemoryIndex([], "v1"))
    assert llm.configs == [None]


async def test_trace_is_captured_at_schedule_time():
    # /stop swaps the runner's Langfuse handler (reset_langfuse_handler); a task
    # scheduled before the swap keeps the handler it was given, and the next turn's
    # config does not leak into it.
    first, second = Handler(), Handler()
    llm = RecordingLLM()
    msgs = [HumanMessage(content="x", id="h1")]
    schedule_extraction(
        "t1",
        extract_and_save(make_llm_extractor(llm), Provider(), [AGENT], msgs, MemoryConfig()),
        trace=trace_config(_turn_config([first])),
    )
    later = trace_config(_turn_config([second]))
    assert later is not None and later["callbacks"] == [second]
    await drain_extractions("t1")
    assert llm.configs[0]["callbacks"] == [first]
