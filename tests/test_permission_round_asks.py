"""Several approval prompts in one tool round, on the real root graph.

LangGraph hands resume values back by position when a node re-runs. Before the fix, a grant saved mid-round
changed which calls asked on the re-run, so an answer reached the wrong call: a denied call ran and got a
durable grant, and an allowed call ran twice.
"""

from __future__ import annotations

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from typing_extensions import TypedDict

from ziro.graph.interrupts import InterruptRequest, InterruptResponse, resume_value
from ziro.permissions.models import PermissionPolicy
from ziro.permissions.store import load_durable_grants, save_durable_grant


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")


def _setup(policy: PermissionPolicy, *, pausing: bool = False):
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append("deploy")
        return "deployed"

    @tool
    def wipe(target: str) -> str:
        """Wipe a database."""
        ran.append("wipe")
        return "wiped"

    @tool
    def confirm(question: str) -> str:
        """Ask the user a question mid-run, as ask_user_question and request_handoff do."""
        from ziro.graph.interrupts import InterruptKind, InterruptRequest, raise_interrupt

        resp = raise_interrupt(InterruptRequest(kind=InterruptKind.HANDOFF, reason=question))
        ran.append(f"confirm:{resp.action}")
        return resp.action

    second = ({"name": "confirm", "args": {"question": "ok?"}, "id": "c2"} if pausing
              else {"name": "wipe", "args": {"target": "prod"}, "id": "c2"})

    class Model:
        def bind_tools(self, *a, **k):
            return self

        def with_retry(self, *a, **k):
            return self

        def invoke(self, msgs, *a, **k):
            if any(isinstance(m, ToolMessage) for m in msgs):
                return AIMessage("done")
            return AIMessage("", tool_calls=[{"name": "deploy", "args": {"target": "prod"}, "id": "c1"}, second])

        async def ainvoke(self, msgs, *a, **k):
            return self.invoke(msgs)

    store = InMemoryStore()
    spec = AgentSpec(name="p", tools=ToolConfig(core=(deploy, wipe, confirm)), permissions=policy)
    graph = build_graph(Model(), store, InMemorySaver(), profile=SpecProfile(spec))
    return graph, store, ran


async def _drive(graph, answers, between=None, between_second=None):
    cfg = {"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "p"}}
    out = await graph.ainvoke({"messages": [HumanMessage("go")]}, cfg)
    asked: list[str] = []
    for answer in answers:
        ints = out.get("__interrupt__")
        if not ints:
            break
        asked.append(ints[0].value["payload"].get("tool", ints[0].value["kind"]))
        if between is not None:
            between()
            between = None
        if between_second is not None and len(asked) == 2:
            between_second()
        resume = {i.id: resume_value(InterruptRequest(**i.value), InterruptResponse(action=answer)) for i in ints}
        out = await graph.ainvoke(Command(resume=resume), cfg)
    assert not out.get("__interrupt__")
    results = {m.tool_call_id: m for m in out["messages"] if isinstance(m, ToolMessage)}
    return asked, results


def test_allow_always_then_deny_runs_only_the_allowed_call():
    graph, store, ran = _setup(PermissionPolicy(ask=["custom:*"]))
    asked, results = asyncio.run(_drive(graph, ["allow_always", "deny"]))
    assert asked == ["custom:deploy", "custom:wipe"]
    assert ran == ["deploy"]
    assert results["c2"].status == "error"
    assert load_durable_grants(store, "u", "p") == {"custom:deploy"}


def test_allowed_call_runs_once_when_a_later_call_asks():
    graph, _, ran = _setup(PermissionPolicy(allow=["custom:deploy"], ask=["custom:wipe"]))
    asked, results = asyncio.run(_drive(graph, ["allow"]))
    assert asked == ["custom:wipe"]
    assert ran == ["deploy", "wipe"]
    assert results["c1"].status != "error" and results["c2"].status != "error"


def test_an_answer_for_another_call_is_not_applied():
    # Another session grants deploy while this one is paused on deploy's prompt: on resume deploy no longer
    # asks, so the answer meant for deploy would be handed to wipe's prompt. It must not approve wipe.
    graph, store, ran = _setup(PermissionPolicy(ask=["custom:*"]))
    asked, results = asyncio.run(_drive(
        graph, ["allow", "allow"], between=lambda: save_durable_grant(store, "u", "p", "custom:deploy")))
    assert asked == ["custom:deploy"]
    assert ran == ["deploy"]
    assert results["c2"].status == "error" and "different call" in results["c2"].content


def test_grant_does_not_shift_an_answer_given_inside_a_tool():
    # deploy is approved "always" in the gate pass; confirm then pauses inside the run pass. On resume the node
    # re-runs: had the grant been saved already, deploy would not ask and confirm would get "allow_always".
    graph, store, ran = _setup(PermissionPolicy(ask=["custom:deploy"]), pausing=True)
    asked, _ = asyncio.run(_drive(graph, ["allow_always", "yes, go ahead"]))
    assert asked[0] == "custom:deploy"
    # deploy runs again on resume: a pausing tool re-running earlier calls of its round is F45 phase 0 work
    assert [r for r in ran if r.startswith("confirm")] == ["confirm:yes, go ahead"]
    assert load_durable_grants(store, "u", "p") == {"custom:deploy"}


def test_in_tool_answer_for_another_request_is_refused():
    # deploy is approved once; confirm pauses inside the run pass. While paused, deploy gets a durable grant from
    # elsewhere, so on resume deploy no longer asks and the replay hands confirm the answer given for deploy.
    graph, store, ran = _setup(PermissionPolicy(ask=["custom:deploy"]), pausing=True)
    asked, results = asyncio.run(_drive(
        graph, ["allow", "yes"], between_second=lambda: save_durable_grant(store, "u", "p", "custom:deploy")))
    assert not any(r.startswith("confirm") for r in ran)
    assert results["c2"].status == "error" and "different question" in results["c2"].content


def test_hook_confirmation_never_receives_the_permission_answer():
    # One call asks twice in one node run: its permission prompt, then a plugin hook's confirmation. If the first
    # prompt disappears on the re-run (a grant arrived), its replayed answer must not answer the second.
    from langgraph.graph import END, START, StateGraph
    from typing_extensions import TypedDict

    from ziro.graph.interrupts import MisroutedAnswer, request_permission

    granted = {"now": False}

    class S(TypedDict):
        out: str

    def node(_: S) -> S:
        try:
            if not granted["now"]:
                request_permission("custom:x", {}, call_id="c1")
            resp = request_permission("custom:x", {}, options=["allow", "deny"], call_id="c1", stage="hook")
        except MisroutedAnswer:
            return {"out": "refused"}
        return {"out": resp.action}

    g = StateGraph(S)
    g.add_node("n", node)
    g.add_edge(START, "n")
    g.add_edge("n", END)
    app = g.compile(checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "t"}}
    out = app.invoke({"out": ""}, cfg)
    req = InterruptRequest(**out["__interrupt__"][0].value)
    out = app.invoke(Command(resume={out["__interrupt__"][0].id: resume_value(req, InterruptResponse(action="allow"))}), cfg)
    granted["now"] = True
    intr = out["__interrupt__"][0]
    out = app.invoke(Command(resume={intr.id: resume_value(InterruptRequest(**intr.value), InterruptResponse(action="deny"))}), cfg)
    assert out["out"] == "refused"



class _Out(TypedDict):
    out: str


def _two_asks_graph(skip_first: dict[str, bool]):
    from langgraph.graph import END, START, StateGraph

    from ziro.graph.interrupts import CURRENT_CALL, InterruptKind, MisroutedAnswer, ToolCall, raise_interrupt

    def ask(reason: str):
        return raise_interrupt(InterruptRequest(kind=InterruptKind.ASK_USER_QUESTION, reason=reason, options=["a", "b"]))

    def node(state: _Out) -> dict[str, str]:
        token = CURRENT_CALL.set(ToolCall("c1"))  # what the tool node does around each call
        try:
            if not skip_first["now"]:
                ask("first?")
            resp = ask("second?")
        except MisroutedAnswer:
            return {"out": "refused"}
        finally:
            CURRENT_CALL.reset(token)
        return {"out": resp.action}

    g = StateGraph(_Out)
    g.add_node("n", node)
    g.add_edge(START, "n")
    g.add_edge("n", END)
    return g.compile(checkpointer=InMemorySaver())


def _answer(intr, action: str) -> dict:
    return resume_value(InterruptRequest(**intr.value), InterruptResponse(action=action))


def test_two_prompts_from_one_call_get_different_ids():
    # One tool asks twice. If the first prompt is gone on the re-run, LangGraph replays the first answer into
    # the second prompt by position; the two ids must differ so that answer is refused.
    skip = {"now": False}
    app = _two_asks_graph(skip)
    cfg = {"configurable": {"thread_id": "t"}}
    first = app.invoke({"out": ""}, cfg)["__interrupt__"][0]
    second = app.invoke(Command(resume={first.id: _answer(first, "a")}), cfg)["__interrupt__"][0]
    assert first.value["payload"]["request_id"] != second.value["payload"]["request_id"]
    skip["now"] = True
    out = app.invoke(Command(resume={second.id: _answer(second, "b")}), cfg)
    assert out["out"] == "refused"


def test_an_answer_without_an_id_is_refused():
    # A driver that resumes a named prompt without echoing its id is refused rather than trusted.
    app = _two_asks_graph({"now": True})
    cfg = {"configurable": {"thread_id": "t"}}
    intr = app.invoke({"out": ""}, cfg)["__interrupt__"][0]
    out = app.invoke(Command(resume={intr.id: InterruptResponse(action="a").model_dump()}), cfg)
    assert out["out"] == "refused"
