"""F58 Task 3: the ``agent_node`` steer seam.

A steer is taken once per model step, guarded, delivered after the history and
before the request-only tail, and confirmed through the ``steers_delivered``
state channel so a step that did not commit loses nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, cast

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from ziro.graph.interrupts import InterruptRequest, InterruptResponse, resume_value
from ziro.graph.state import is_steer
from ziro.graph.steer import Steer, steer_message
from ziro.hooks.models import HookContext, HookDecision, HookEvent, HooksConfig, HookSpec
from ziro.queue.session import SessionQueue

if TYPE_CHECKING:
    from ziro.guardrails.evaluator import GuardrailEvaluator
    from ziro.guardrails.models import GuardrailBackend
    from ziro.graph.state import AgentState
    from ziro.hooks import HookRunner


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))


def _cfg(**extra: Any) -> RunnableConfig:
    """A run config for the spec agent the helpers build (thread ``t``, user ``u``)."""
    conf: dict[str, Any] = {"thread_id": "t", "user_id": "u", "agent_id": "p"}
    conf.update(extra)
    return {"configurable": conf}


def _runner(*specs: HookSpec) -> "HookRunner":
    """A sync hook runner over these specs, as the graph wires one."""
    from ziro.hooks import HookRegistry, HookRunner

    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=list(specs))))


def _block_steer_hook(ctx: HookContext) -> HookDecision:
    if "secret" in str(ctx.event_data.get("prompt") or ""):
        return HookDecision(verb="deny", reason="no secrets")
    return HookDecision()


_steer_hook_prompts: list[str] = []
_steer_hook_flags: list[bool] = []
_hook_events: list[str] = []


def _record_steer_hook(ctx: HookContext) -> HookDecision:
    _steer_hook_prompts.append(str(ctx.event_data.get("prompt") or ""))
    _steer_hook_flags.append(ctx.event_data.get("steer") is True)
    return HookDecision(context="hook context", notices=["checked the steer"])


def _record_event_hook(ctx: HookContext) -> HookDecision:
    _hook_events.append(ctx.event.value)
    return HookDecision()


class ScriptedModel:
    """A fake chat model: one scripted step (message, exception or callable) per invoke."""

    def __init__(self, *steps: Any) -> None:
        self.steps = list(steps)
        self.requests: list[list[BaseMessage]] = []

    def bind_tools_uncallable(self, tools: list[Any]) -> "ScriptedModel":
        return self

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


def _graph(
    model: "ScriptedModel",
    body: Callable[[], object] | None = None,
    guard_backend: "GuardrailBackend | None" = None,
    hooks: HooksConfig | None = None,
):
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
        hooks=hooks,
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


def _guard(word: str = "bad") -> "GuardrailEvaluator":
    from ziro.guardrails.evaluator import GuardrailEvaluator
    from ziro.guardrails.models import PolicyConfig, PolicyRule

    rule = PolicyRule(
        name="block_it", description="test rule", refusal_message="no", backend="only"
    )
    return GuardrailEvaluator(PolicyConfig(input_rules=[rule]), {"only": _BlockingBackend(word)})


def _node(
    model: "ScriptedModel",
    *,
    input_guard: "GuardrailEvaluator | None" = None,
    hard_budget: int | None = None,
    runner: "HookRunner | None" = None,
):
    from ziro.graph.nodes import make_agent_node
    from ziro.tools.registry import ToolRegistry

    return make_agent_node(
        model,
        ToolRegistry(),
        [],
        [],
        InMemoryStore(),
        runner=runner,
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


def test_hook_blocked_steer_dropped_with_notice() -> None:
    """A UserPromptSubmit hook that denies a steer drops it: never sent, never restored."""
    q = SessionQueue()
    handle = q.begin_turn()
    q.put("steer", "please scan my secret")
    model = ScriptedModel(AIMessage("done"))
    node = _node(
        model,
        runner=_runner(HookSpec(name="b", event=HookEvent.pre_turn, python=f"{__name__}:_block_steer_hook")),
    )

    update = node({"messages": [HumanMessage("go")], "active_tools": []}, _cfg(steer_source=handle))

    assert not any(is_steer(m) for m in model.requests[0])
    assert not any(is_steer(m) for m in update["messages"])
    assert "steers_delivered" not in update
    assert update["turn_notices"] == ["steer blocked by hook: no secrets"]
    assert len(q) == 0  # dropped, so settle cannot put it back


def test_hook_sees_the_steer_text_and_allows_it() -> None:
    """The hook runs on the steer's own text (not the turn's prompt) and its allow delivers."""
    _steer_hook_prompts.clear()
    _steer_hook_flags.clear()
    q = SessionQueue()
    handle = q.begin_turn()
    item = q.put("steer", "use pytest")
    assert item is not None
    model = ScriptedModel(AIMessage("done"))
    node = _node(
        model,
        runner=_runner(HookSpec(name="r", event=HookEvent.pre_turn, python=f"{__name__}:_record_steer_hook")),
    )

    update = node({"messages": [HumanMessage("go")], "active_tools": []}, _cfg(steer_source=handle))

    assert _steer_hook_prompts == ["use pytest"]
    assert _steer_hook_flags == [True]  # the hook is told this is a steer, not a new turn
    assert "checked the steer" in update["turn_notices"]  # a hook notice reaches the user
    assert _steer_texts(model.requests[0]) == ["use pytest"]
    assert update["steers_delivered"] == [item.token]


def test_no_prompt_hook_leaves_the_request_byte_identical() -> None:
    """A hook set without a UserPromptSubmit hook changes nothing in the request."""
    _hook_events.clear()
    plain_queue = SessionQueue()
    plain_handle = plain_queue.begin_turn()
    plain_queue.put("steer", "use pytest")
    plain = ScriptedModel(AIMessage("done"))
    _node(plain)({"messages": [HumanMessage("go")], "active_tools": []}, _cfg(steer_source=plain_handle))

    hooked_queue = SessionQueue()
    hooked_handle = hooked_queue.begin_turn()
    hooked_queue.put("steer", "use pytest")
    hooked = ScriptedModel(AIMessage("done"))
    node = _node(
        hooked,
        # bound to post_model, so no UserPromptSubmit hook exists for the steer
        runner=_runner(HookSpec(name="r", event=HookEvent.post_model, python=f"{__name__}:_record_event_hook")),
    )
    node({"messages": [HumanMessage("go")], "active_tools": []}, _cfg(steer_source=hooked_handle))

    assert _hook_events == ["post_model"]  # no pre_turn hook ran for the steer
    assert [(m.type, str(m.content)) for m in hooked.requests[0]] == [
        (m.type, str(m.content)) for m in plain.requests[0]
    ]
    assert _steer_texts(hooked.requests[0]) == ["use pytest"]


async def test_the_graph_wires_its_hook_runner_into_the_steer_seam() -> None:
    """The built graph hands `agent_node` its hook runner, so a blocking UserPromptSubmit drops a steer."""
    q = SessionQueue()
    handle = q.begin_turn()
    model = ScriptedModel(_tool_call("do_step"), AIMessage("done"))
    graph = _graph(
        model,
        body=lambda: q.put("steer", "please scan my secret"),
        hooks=HooksConfig(
            hooks=[
                HookSpec(
                    name="b", event=HookEvent.pre_turn, python=f"{__name__}:_block_steer_hook"
                )
            ]
        ),
    )

    final = await graph.ainvoke({"messages": [HumanMessage("go")]}, _cfg(steer_source=handle))

    assert not any(is_steer(m) for m in model.requests[-1])
    assert not any(is_steer(m) for m in final["messages"])
    assert "steer blocked by hook: no secrets" in final["turn_notices"]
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
    """A step that raises carried the steer but committed nothing, so it waits again."""
    q = SessionQueue()
    handle = q.begin_turn()
    model = ScriptedModel(_tool_call("do_step"), RuntimeError("boom"))
    graph = _graph(model, body=lambda: q.put("steer", "take two"))

    with pytest.raises(RuntimeError):
        await graph.ainvoke({"messages": [HumanMessage("go")]}, _cfg(steer_source=handle))

    # The failing request DID carry the steer; it is state that never recorded it.
    assert _steer_texts(model.requests[-1]) == ["take two"]
    state = (await graph.aget_state(_cfg())).values
    assert state.get("steers_delivered", []) == []
    q.settle(handle, set(state.get("steers_delivered", [])))
    assert q.count("steer") == 1  # back to waiting, not lost
    assert not q.items()[0].in_flight
    # A fresh turn's handle really does get it back.
    assert [steer.text for steer in q.begin_turn().take()] == ["take two"]


async def test_resume_old_steer_does_not_confirm_new() -> None:
    """A token an earlier turn already recorded cannot confirm this turn's steer."""
    q = SessionQueue()
    model = ScriptedModel(AIMessage("earlier"), RuntimeError("boom"))
    graph = _graph(model)
    # An earlier turn's delivered token is still in the channel (nothing reset it).
    await graph.ainvoke(
        {"messages": [HumanMessage("earlier")], "steers_delivered": ["old-token"]}, _cfg()
    )

    new = q.put("steer", "new one")
    assert new is not None
    handle = q.begin_turn()
    with pytest.raises(RuntimeError):
        await graph.ainvoke({"messages": [HumanMessage("go")]}, _cfg(steer_source=handle))

    state = (await graph.aget_state(_cfg())).values
    delivered = set(state["steers_delivered"])
    assert delivered == {"old-token"}  # the stale token, never the new steer's
    q.settle(handle, delivered)
    assert q.count("steer") == 1
    assert q.items()[0].token == new.token
    assert not q.items()[0].in_flight


def test_compaction_mid_turn_does_not_resend_steer() -> None:
    """The real compaction node can fold a delivered steer into the summary mid-turn.

    The ``steers_delivered`` channel, not a message scan, then confirms delivery,
    so settle removes the steer instead of sending it twice."""
    q = SessionQueue()
    handle = q.begin_turn()
    item = q.put("steer", "use pytest " * 200)  # long enough that the cut passes it
    assert item is not None
    model = ScriptedModel(AIMessage("done"))
    node = _node(model)

    history: list[BaseMessage] = [
        HumanMessage("go", id="h1"),
        AIMessage("", tool_calls=[{"name": "nope", "args": {}, "id": "c1"}], id="a1"),
        ToolMessage("r", tool_call_id="c1", id="t1"),
    ]
    update = node({"messages": history, "active_tools": []}, _cfg(steer_source=handle))
    delivered = set(update["steers_delivered"])
    assert delivered == {item.token}
    assert [m.type for m in update["messages"]] == ["human", "ai"]
    steer_msg = update["messages"][0].model_copy(update={"id": "s1"})

    from ziro.compaction.models import CompactionConfig
    from ziro.compaction.node import make_compaction_node

    def _summarize(
        existing_summary: str, dropped: Sequence[BaseMessage], instructions: str = ""
    ) -> str:
        return "folded"

    compaction = make_compaction_node(
        _summarize,
        CompactionConfig(enabled=True, strategy="hybrid", keep_recent_min=1),
        model="test-model",
        window=100,
        schema_bytes_fn=lambda active: 0,
    )
    state = cast(
        "AgentState",
        {
            "messages": [*history, steer_msg, *update["messages"][1:]],
            "turn_notices": [],
            "active_tools": [],
            "steers_delivered": update["steers_delivered"],
        },
    )
    dropped = compaction(state, _cfg())

    assert dropped["running_summary"] == "folded"
    assert "s1" in {m.id for m in dropped["messages"]}  # the steer is folded away
    assert "steers_delivered" not in dropped  # the confirmation channel survives the fold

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

    note = model.requests[0][-1]
    # Two rounds happened; a steer resetting the count would leave one and no nudge.
    assert "Tool-call budget reached (2 rounds)" in note.content
    assert _steer_texts([model.requests[0][-2]]) == ["still on the same task"]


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
        config=_cfg(steer_source=handle),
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
