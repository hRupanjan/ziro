"""F58 Task 3: the ``agent_node`` steer seam.

A steer is taken once per model step, guarded, delivered after the history and
before the request-only tail, and confirmed through the ``steers_delivered``
state channel so a step that did not commit loses nothing.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from ziro.graph.interrupts import InterruptRequest, InterruptResponse, resume_value
from ziro.graph.state import STEER, is_steer
from ziro.graph.steer import Steer, steer_message
from ziro.queue.session import SessionQueue


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))


def _cfg(**extra: Any) -> dict[str, Any]:
    conf: dict[str, Any] = {"thread_id": "t", "user_id": "u", "agent_id": "p"}
    conf.update(extra)
    return {"configurable": conf}


class ScriptedModel:
    """A fake chat model: one scripted step (message, exception or callable) per invoke."""

    def __init__(self, *steps: Any) -> None:
        self.steps = list(steps)
        self.requests: list[list[BaseMessage]] = []

    def bind_tools(self, tools: list[Any], *args: Any, **kwargs: Any) -> "ScriptedModel":
        return self

    def with_retry(self, *args: Any, **kwargs: Any) -> "ScriptedModel":
        return self

    def invoke(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> AIMessage:
        self.requests.append(list(messages))
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        if callable(step):
            return step(messages)
        return step

    async def ainvoke(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> AIMessage:
        return self.invoke(messages)


def _tool_call(name: str, call_id: str = "c1") -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": {"target": "x"}, "id": call_id}])


def _graph(model: Any, body=None, guard_backend: Any = None):
    """A spec agent whose one tool can put a steer on the queue mid-turn."""
    from ziro.graph.graph import build_graph
    from ziro.permissions.models import PermissionPolicy
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, Guardrails, ToolConfig

    @tool
    def do_step(target: str) -> str:
        """Run one step."""
        if body is not None:
            body()
        return "stepped"

    spec = AgentSpec(
        name="p",
        tools=ToolConfig(core=(do_step,)),
        permissions=PermissionPolicy(default_action="allow"),
        guardrails=Guardrails(input=(guard_backend,)) if guard_backend is not None else None,
    )
    return build_graph(model, InMemoryStore(), InMemorySaver(), profile=SpecProfile(spec))


class _BlockingBackend:
    """A guardrail backend that blocks any text containing ``word``."""

    def __init__(self, word: str) -> None:
        self.word = word

    def prepare_input(self, rule: object, text: str) -> str:
        return text

    def batch(self, inputs: list) -> list:
        from ziro.guardrails.models import GuardrailDecision

        return [
            GuardrailDecision(
                allowed=self.word not in text,
                reason="policy says no" if self.word in text else "ok",
                category="test",
            )
            for text in inputs
        ]


def _guard(word: str = "bad") -> Any:
    from ziro.guardrails.evaluator import GuardrailEvaluator
    from ziro.guardrails.models import PolicyConfig, PolicyRule

    rule = PolicyRule(
        name="block_it", description="test rule", refusal_message="no", backend="only"
    )
    return GuardrailEvaluator(PolicyConfig(input_rules=[rule]), {"only": _BlockingBackend(word)})


def _node(model: Any, *, input_guard: Any = None, hard_budget: int | None = None):
    from ziro.graph.nodes import make_agent_node
    from ziro.tools.registry import ToolRegistry

    return make_agent_node(
        model,
        ToolRegistry(),
        [],
        [],
        InMemoryStore(),
        input_guard=input_guard,
        hard_budget=hard_budget,
    )


def _steer_texts(messages: list[BaseMessage]) -> list[str]:
    return [str(m.content).rsplit("\n\n", 1)[-1] for m in messages if is_steer(m)]


async def test_steer_during_tool_round_in_next_request_and_state() -> None:
    q = SessionQueue()
    handle = q.begin_turn()
    model = ScriptedModel(_tool_call("do_step"), AIMessage("done"))
    graph = _graph(model, body=lambda: q.put("steer", "use pytest"))

    final = await graph.ainvoke({"messages": [HumanMessage("go")]}, _cfg(steer_source=handle))

    request = model.requests[-1]
    assert is_steer(request[-1]), "the steer is the last thing before the (empty) tail"
    assert _steer_texts(request) == ["use pytest"]
    assert [m.type for m in final["messages"]] == ["human", "ai", "tool", "human", "ai"]
    assert is_steer(final["messages"][3])
    assert final["messages"][-1].content == "done"
    assert final["steers_delivered"] == [q.items()[0].token]


async def test_two_steers_keep_order() -> None:
    q = SessionQueue()
    handle = q.begin_turn()
    model = ScriptedModel(_tool_call("do_step"), AIMessage("done"))
    graph = _graph(model, body=lambda: (q.put("steer", "first"), q.put("steer", "second")))

    final = await graph.ainvoke({"messages": [HumanMessage("go")]}, _cfg(steer_source=handle))

    request = model.requests[-1]
    assert _steer_texts(request) == ["first", "second"]
    assert _steer_texts(final["messages"]) == ["first", "second"]
    assert final["steers_delivered"] == [item.token for item in q.items()]


def test_blocked_steer_dropped_with_notice() -> None:
    q = SessionQueue()
    handle = q.begin_turn()
    q.put("steer", "this is bad")
    model = ScriptedModel(AIMessage("done"))
    node = _node(model, input_guard=_guard("bad"))

    update = node(
        {"messages": [HumanMessage("go")], "active_tools": []},
        _cfg(steer_source=handle),
    )

    assert not any(is_steer(m) for m in model.requests[0])
    assert not any(is_steer(m) for m in update["messages"])
    assert "steers_delivered" not in update
    assert update["turn_notices"] == ["steer blocked: policy says no"]
    assert len(q) == 0  # dropped, so settle cannot put it back


async def test_the_graph_wires_its_input_guard_into_the_steer_seam() -> None:
    """The built graph hands `agent_node` the evaluator, so a blocked steer never rides a request."""
    q = SessionQueue()
    handle = q.begin_turn()
    model = ScriptedModel(_tool_call("do_step"), AIMessage("done"))
    graph = _graph(
        model,
        body=lambda: q.put("steer", "this is bad"),
        guard_backend=_BlockingBackend("bad"),
    )

    final = await graph.ainvoke({"messages": [HumanMessage("go")]}, _cfg(steer_source=handle))

    assert not any(is_steer(m) for m in model.requests[-1])
    assert not any(is_steer(m) for m in final["messages"])
    assert "steer blocked: policy says no" in final["turn_notices"]
    assert "steers_delivered" not in final
    assert len(q) == 0


class _ParentSource:
    """A source handing out a steer whose note does not exist yet (F47)."""

    def __init__(self) -> None:
        self.dropped: list[int] = []
        self.returned: list[Steer] = [
            Steer(id=7, token="tok", text="from my parent", source="parent")
        ]

    def take(self) -> list[Steer]:
        return self.returned

    def drop(self, steer_id: int) -> None:
        self.dropped.append(steer_id)


def test_a_steer_with_no_note_is_dropped_not_crashing() -> None:
    source = _ParentSource()
    model = ScriptedModel(AIMessage("done"))
    node = _node(model)

    update = node(
        {"messages": [HumanMessage("go")], "active_tools": []},
        _cfg(steer_source=source),
    )

    assert not any(is_steer(m) for m in model.requests[0])
    assert update["turn_notices"] == ["steer dropped: unsupported source parent"]
    assert source.dropped == [7]
    assert "steers_delivered" not in update


async def test_failed_step_restores_steer() -> None:
    q = SessionQueue()
    handle = q.begin_turn()
    model = ScriptedModel(_tool_call("do_step"), RuntimeError("boom"))
    graph = _graph(model, body=lambda: q.put("steer", "take two"))

    with pytest.raises(RuntimeError):
        await graph.ainvoke({"messages": [HumanMessage("go")]}, _cfg(steer_source=handle))

    state = (await graph.aget_state(_cfg())).values
    assert state.get("steers_delivered", []) == []
    q.settle(handle, set(state.get("steers_delivered", [])))
    assert q.count("steer") == 1  # back to waiting, not lost


async def test_resume_old_steer_does_not_confirm_new() -> None:
    q = SessionQueue()
    handle = q.begin_turn()
    new = q.put("steer", "new one")
    assert new is not None
    model = ScriptedModel(RuntimeError("boom"))
    graph = _graph(model)

    old = steer_message(Steer(id=1, token="old-token", text="from an earlier session"))
    with pytest.raises(RuntimeError):
        await graph.ainvoke({"messages": [HumanMessage("go"), old]}, _cfg(steer_source=handle))

    state = (await graph.aget_state(_cfg())).values
    delivered = {m.additional_kwargs[STEER] for m in state["messages"] if is_steer(m)}
    assert delivered == {"old-token"}  # the resumed thread's old steer, not the new one
    q.settle(handle, delivered)
    assert q.count("steer") == 1
    assert q.items()[0].token == new.token


def test_compaction_mid_turn_does_not_resend_steer() -> None:
    q = SessionQueue()
    handle = q.begin_turn()
    item = q.put("steer", "use pytest")
    assert item is not None
    model = ScriptedModel(AIMessage("done"))
    node = _node(model)

    update = node(
        {"messages": [HumanMessage("go")], "active_tools": []}, _cfg(steer_source=handle)
    )
    delivered = set(update["steers_delivered"])
    assert delivered == {item.token}

    # Compaction folded the steer into the running summary and dropped the message
    # in the same turn: the channel, not a message scan, is what confirms delivery.
    compacted = [m for m in update["messages"] if not is_steer(m)]
    assert compacted  # the answer survives the fold
    q.settle(handle, delivered)
    assert q.count("steer") == 0
    assert q.begin_turn().take() == []


def test_steer_keeps_tool_round_budget() -> None:
    q = SessionQueue()
    handle = q.begin_turn()
    q.put("steer", "still on the same task")
    model = ScriptedModel(AIMessage("done"))
    node = _node(model, hard_budget=2)
    history: list[BaseMessage] = [
        HumanMessage("go"),
        AIMessage("", tool_calls=[{"name": "nope", "args": {}, "id": "a"}]),
        ToolMessage("r", tool_call_id="a"),
        steer_message(Steer(id=99, token="earlier", text="keep going")),
        AIMessage("", tool_calls=[{"name": "nope", "args": {}, "id": "b"}]),
        ToolMessage("r", tool_call_id="b"),
    ]

    node({"messages": history, "active_tools": []}, _cfg(steer_source=handle))

    prompt = model.requests[0][0]
    # Two rounds happened; a steer resetting the count would leave one and no nudge.
    assert "Tool-call budget reached (2 rounds)" in prompt.content
    assert _steer_texts([model.requests[0][-1]]) == ["still on the same task"]


async def test_steer_during_open_prompt_delivered_after_answer() -> None:
    q = SessionQueue()
    handle = q.begin_turn()

    @tool
    def confirm(target: str) -> str:
        """Ask the user mid-run."""
        from ziro.graph.interrupts import InterruptKind, raise_interrupt

        resp = raise_interrupt(InterruptRequest(kind=InterruptKind.HANDOFF, reason="ok?"))
        return resp.action

    from ziro.graph.graph import build_graph
    from ziro.permissions.models import PermissionPolicy
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    model = ScriptedModel(_tool_call("confirm"), AIMessage("done"))
    spec = AgentSpec(
        name="p",
        tools=ToolConfig(core=(confirm,)),
        permissions=PermissionPolicy(default_action="allow"),
    )
    graph = build_graph(model, InMemoryStore(), InMemorySaver(), profile=SpecProfile(spec))

    paused = await graph.ainvoke({"messages": [HumanMessage("go")]}, _cfg(steer_source=handle))
    assert "__interrupt__" in paused

    q.put("steer", "typed while the prompt was open")  # the safe point is after the answer
    resume = {
        intr.id: resume_value(InterruptRequest(**intr.value), InterruptResponse(action="yes"))
        for intr in paused["__interrupt__"]
    }
    final = await graph.ainvoke(Command(resume=resume), _cfg(steer_source=handle))

    assert [m.type for m in final["messages"]] == ["human", "ai", "tool", "human", "ai"]
    assert isinstance(final["messages"][2], ToolMessage)
    assert is_steer(final["messages"][3])
    assert final["messages"][-1].content == "done"
    assert is_steer(model.requests[-1][-1])


async def test_child_config_has_no_steer_source(monkeypatch) -> None:
    from ziro.compaction.models import CompactionConfig
    from ziro.core.agent_models import ToolPolicy
    from ziro.core.retry import RetryConfig
    from ziro.subagents import orchestrator
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import SpawnContext
    from ziro.tools.registry import ToolRegistry

    class Child:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def ainvoke(self, state, config, **kwargs):
            self.calls.append(config)
            return {"messages": [AIMessage("done")]}

    def profile(agent_id: str):
        return type(
            "P",
            (),
            {
                "agent_id": agent_id,
                "name": agent_id,
                "description": "",
                "model": None,
                "enabled": True,
                "skills": [],
                "load_tool_policy": lambda self: ToolPolicy(),
                "load_compaction_config": lambda self: CompactionConfig(),
                "load_retry_config": lambda self: RetryConfig(),
            },
        )()

    child = Child()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: child)
    monkeypatch.setattr(orchestrator, "get_subagent_profile", profile, raising=False)

    handle = SessionQueue().begin_turn()
    result = await orchestrator.run_subagent(
        "scout",
        "a task",
        state={"subagent_runs": []},
        config=cast("RunnableConfig", _cfg(steer_source=handle)),
        spawn_ctx=SpawnContext(
            llm=object(), store=InMemoryStore(), checkpointer=None, registry=ToolRegistry()
        ),
        policy=SpawnPolicy(max_depth=1, max_spawns_per_thread=8, enabled=True),
    )

    assert result.status == "completed"
    assert "steer_source" not in child.calls[0]["configurable"]


def test_no_source_no_change() -> None:
    reply = AIMessage("done")
    model = ScriptedModel(reply)
    node = _node(model)

    update = node(
        {"messages": [HumanMessage("hi")], "active_tools": []},
        {"configurable": {"user_id": "u", "thread_id": "t"}},
    )

    request = model.requests[0]
    assert [m.type for m in request] == ["system", "human"]  # no steer, no tail
    assert list(update) == ["messages"]
    assert update["messages"] == [reply]
