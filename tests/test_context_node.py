from langchain_core.messages import AIMessage, HumanMessage

from ziro.context.node import make_context_node
from ziro.context.types import ContextSnapshot


class Profile:
    agent_id = "coder"


class Provider:
    key = "a"
    order = 10
    def __init__(self, value):
        self.value, self.calls = value, 0
    async def snapshot(self, turn):
        self.calls += 1
        if isinstance(self.value, Exception):
            raise self.value
        return None if self.value is None else ContextSnapshot(self.key, str(self.value), str(self.value))


async def test_first_turn_full_then_changed_and_removed():
    p = Provider("x")
    node = make_context_node([p], Profile())
    cfg = {"configurable": {"agent_id": "coder"}}
    out = await node({"messages": [HumanMessage("hi")]}, cfg)
    assert out["context_owner"] == "coder:"
    assert out["messages"][0].additional_kwargs["ziro_context"] == "full"
    assert "## a\nx" in out["messages"][0].content
    p.value = "y"
    out = await node({"messages": [HumanMessage("next")], "context": out["context"], "context_owner": "coder:"}, cfg)
    assert out["messages"][0].additional_kwargs["ziro_context"] == "changes"
    assert "## a (changed)\ny" in out["messages"][0].content
    p.value = None
    out = await node({"messages": [HumanMessage("third")], "context": out["context"], "context_owner": "coder:"}, cfg)
    assert "## a (removed)" in out["messages"][0].content and not out["context"]


async def test_unchanged_turn_and_midturn_do_not_emit_or_call():
    p = Provider("x")
    node = make_context_node([p], Profile())
    cfg = {"configurable": {"agent_id": "coder"}}
    first = await node({"messages": [HumanMessage("hi")]}, cfg)
    p.calls = 0
    out = await node({"messages": [HumanMessage("hi"), AIMessage("done"), HumanMessage("next")],
                      "context": first["context"], "context_owner": "coder:"}, cfg)
    assert "messages" not in out
    p.calls = 0
    out = await node({"messages": [HumanMessage("hi"), AIMessage("tooling", tool_calls=[{"id":"1","name":"x","args":{}}])],
                      "context": first["context"]}, cfg)
    assert out == {} and p.calls == 0


async def test_reset_resends_pins_without_provider_calls():
    p = Provider("x")
    node = make_context_node([p], Profile())
    out = await node({"messages": [HumanMessage("hi"), AIMessage("tool")], "context": {"a": {"version":"1", "text":"aa"}},
                      "context_reset": True, "running_summary": "S"}, {"configurable": {"agent_id":"coder"}})
    assert p.calls == 0 and out["context_reset"] is False
    assert "## Summary of earlier conversation\nS" in out["messages"][0].content
