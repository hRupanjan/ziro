from unittest.mock import MagicMock

from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

seen: list = []
ran: list = []


def _rec(ctx):
    seen.append((ctx.event.value, dict(ctx.event_data)))
    return HookDecision()


def _retry(ctx):
    seen.append(ctx.event_data.get("reason"))
    return HookDecision(verb="modify", payload={"retry": True})


def _block(ctx):
    return HookDecision(verb="deny", reason="enough")


def _rude_block(ctx):
    return HookDecision(verb="deny", reason="\x1b[31mno‮ " + "x" * 2000)


def _batch_ctx(ctx):
    return HookDecision(context="</ziro-context> " + "y" * 4000)


def _boom(ctx):
    raise RuntimeError("hook crashed")


def _runner(**fns):
    specs = [HookSpec(name=k, event=HookEvent(k.rsplit("__", 1)[0]), python=f"{__name__}:{v}") for k, v in fns.items()]
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)))


def _tool(name="spy"):
    def fn(query: str = "") -> str:
        ran.append(query)
        return f"ran {query}"
    return StructuredTool.from_function(fn, name=name, description="d")


def _reg():
    return MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None, source_of=lambda q: "local")


def _state(*calls):
    return {"messages": [AIMessage("", tool_calls=[{"name": n, "args": a, "id": i} for n, a, i in calls])],
            "active_tools": []}


CFG = {"configurable": {"user_id": "u", "thread_id": "t"}}


def _deny_policy():
    from ziro.permissions.models import PermissionPolicy

    return PermissionPolicy(default_action="deny", dangerous_default_deny=[])


async def test_permission_denied_fires_on_policy_deny_and_retry_hint():
    from ziro.graph.nodes import make_dynamic_tool_node

    seen.clear()
    ran.clear()
    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(permission_denied__a="_retry"),
                                  permission_policy=_deny_policy())
    out = await node(_state(("spy", {"query": "q"}, "1")), CFG)
    msg = out["messages"][0]
    assert "not permitted by policy" in msg.content and msg.content.endswith("The hook allows a retry of this call.")
    assert seen and seen[0]
    # the hint never lifts the denial: error status, the tool did not run, and a retry is denied again
    assert msg.status == "error" and ran == []
    again = await node(_state(("spy", {"query": "q"}, "2")), CFG)
    assert again["messages"][0].status == "error" and ran == []


async def test_permission_denied_retry_hint_is_offered_once_per_call():
    from ziro.graph.nodes import make_dynamic_tool_node

    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(permission_denied__a="_retry"),
                                  permission_policy=_deny_policy())
    first = await node(_state(("spy", {"query": "q"}, "1")), CFG)
    assert first["messages"][0].content.endswith("The hook allows a retry of this call.")
    history = _state(("spy", {"query": "q"}, "1"))["messages"] + first["messages"]
    # the same call again: denied again, no second invitation
    same = await node({**_state(("spy", {"query": "q"}, "2")), "messages": history + _state(("spy", {"query": "q"}, "2"))["messages"]}, CFG)
    assert "retry" not in same["messages"][0].content
    # different args are a different call and still get the hint once
    other = await node({**_state(("spy", {"query": "z"}, "3")), "messages": history + _state(("spy", {"query": "z"}, "3"))["messages"]}, CFG)
    assert other["messages"][0].content.endswith("The hook allows a retry of this call.")


async def test_permission_denied_not_fired_for_inactive_tool_or_hook_block():
    from ziro.graph.nodes import make_dynamic_tool_node

    seen.clear()
    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(permission_denied__a="_rec", pre_tool__b="_block"))
    out = await node(_state(("ghost", {}, "1"), ("spy", {"query": "q"}, "2")), CFG)
    assert [m.status for m in out["messages"]] == ["error", "error"] and seen == []


async def test_permission_denied_crashing_hook_keeps_the_denial():
    from ziro.graph.nodes import make_dynamic_tool_node

    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(permission_denied__a="_boom"),
                                  permission_policy=_deny_policy())
    out = await node(_state(("spy", {"query": "q"}, "1")), CFG)
    assert out["messages"][0].status == "error" and "not permitted by policy" in out["messages"][0].content


def _big_tool():
    from langchain_core.tools import StructuredTool

    return StructuredTool.from_function(lambda query="": "r" * 3000, name="spy", description="d")


def _post_ctx(ctx):
    return HookDecision(context="h" * 5000)


async def test_hook_data_fits_the_tool_message_budget_left_by_the_result():
    from ziro.graph.nodes import make_dynamic_tool_node

    node = make_dynamic_tool_node([_big_tool()], [], _reg(), runner=_runner(post_tool__a="_post_ctx"),
                                  max_tool_message_tokens=1000)  # 4000 chars
    out = await node(_state(("spy", {"query": "q"}, "1")), CFG)
    content = out["messages"][0].content
    assert "Hook output" in content and 3000 < len(content) < 4000 + 400  # result 3000 + about the cap, not 2x


async def test_post_tool_batch_once_per_round_with_all_calls():
    from ziro.graph.nodes import make_dynamic_tool_node

    seen.clear()
    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(post_tool_batch__a="_rec"))
    await node(_state(("spy", {"query": "a"}, "1"), ("spy", {"query": "b"}, "2")), CFG)
    (ev, data), = seen
    assert ev == "post_tool_batch"
    assert [(c["tool_use_id"], c["tool_response"]) for c in data["tool_calls"]] == [("1", "ran a"), ("2", "ran b")]


async def test_post_tool_batch_skips_calls_answered_before_a_resume():
    from langchain_core.messages import ToolMessage

    from ziro.graph.nodes import make_dynamic_tool_node

    seen.clear()
    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(post_tool_batch__a="_rec"))
    st = _state(("spy", {"query": "a"}, "1"), ("spy", {"query": "b"}, "2"))
    st["messages"].insert(0, ToolMessage("ran a", tool_call_id="1"))  # the node reads the last message
    await node(st, CFG)
    (_, data), = seen
    assert [c["tool_use_id"] for c in data["tool_calls"]] == ["2"]


async def test_post_tool_batch_context_is_labelled_escaped_and_capped():
    from ziro.graph.nodes import make_dynamic_tool_node

    node = make_dynamic_tool_node([_tool()], [], _reg(), max_tool_message_tokens=100,
                                  runner=_runner(post_tool_batch__a="_batch_ctx"))
    out = await node(_state(("spy", {"query": "a"}, "1"), ("spy", {"query": "b"}, "2")), CFG)
    first, last = out["messages"]
    assert first.content == "ran a"
    assert last.content.startswith("ran b\n\n") and "hook" in last.content.split("\n\n")[1].lower()
    assert "</ziro-context" not in last.content and "&lt;/ziro-context" in last.content
    assert "truncated" in last.content and len(last.content) < 100 * 4 + 400


async def test_post_tool_batch_block_ends_turn():
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.graph.state import HOOK_BLOCK_TAG

    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(post_tool_batch__a="_block"))
    out = await node(_state(("spy", {"query": "a"}, "1")), CFG)
    last = out.update["messages"][-1]
    assert last.additional_kwargs.get(HOOK_BLOCK_TAG) and "enough" in last.content
    assert out.update["turn_notices"] == ["Turn stopped by a PostToolBatch hook: enough"]


async def test_post_tool_batch_block_reason_is_sanitized_and_capped():
    from ziro.graph.nodes import make_dynamic_tool_node

    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(post_tool_batch__a="_rude_block"))
    out = await node(_state(("spy", {"query": "a"}, "1")), CFG)
    for text in (out.update["messages"][-1].content, out.update["turn_notices"][0]):
        assert "stopped by" in text
        assert "\x1b" not in text and "‮" not in text and len(text) < 500


async def test_post_tool_batch_crash_does_not_fail_the_round():
    from ziro.graph.nodes import make_dynamic_tool_node

    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(post_tool_batch__a="_boom"))
    out = await node(_state(("spy", {"query": "a"}, "1")), CFG)
    assert out["messages"][0].content == "ran a"


async def test_graph_routes_to_end_after_a_batch_block():
    from langchain_core.messages import AIMessage as AI

    from ziro.graph.graph import _route_after_tools
    from ziro.graph.state import HOOK_BLOCK_TAG

    from langgraph.graph import END

    blocked = {"messages": [AI("stopped", additional_kwargs={HOOK_BLOCK_TAG: True})]}
    assert _route_after_tools(blocked) == END
    assert _route_after_tools({"messages": [AI("x")]}) == "agent"
    assert _route_after_tools({"messages": []}, "compaction") == "compaction"


async def test_task_created_block_drops_item_and_completed_block_keeps_status():
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tasks.tools import make_todo_tools

    write, update = make_todo_tools()
    reg = MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: f"tasks:{n}", source_of=lambda q: "local")
    node = make_dynamic_tool_node([write, update], [], reg, runner=_runner(task_created__a="_block"))
    out = await node(_state(("write_todos", {"todos": [{"content": "A"}]}, "1")), CFG)
    assert out.update["todos"].todos == []
    assert 'Task "A" was rejected by a hook: enough' in out.update["messages"][0].content

    node = make_dynamic_tool_node([write, update], [], reg, runner=_runner(task_completed__a="_block"))
    st = _state(("update_todo", {"id": "t1", "status": "done"}, "2"))
    st["todos"] = [{"id": "t1", "content": "A", "status": "in_progress"}]
    out = await node(st, CFG)
    assert out.update["todos"] == [{"id": "t1", "status": "in_progress"}]
    assert "Task t1 was kept incomplete by a hook: enough" in out.update["messages"][0].content


async def test_task_events_fire_created_then_completed_with_subject():
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tasks.tools import make_todo_tools

    seen.clear()
    write, update = make_todo_tools()
    reg = MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: f"tasks:{n}", source_of=lambda q: "local")
    node = make_dynamic_tool_node([write, update], [], reg,
                                  runner=_runner(task_created__a="_rec", task_completed__b="_rec"))
    st = _state(("write_todos", {"todos": [{"id": "old", "content": "Old", "status": "done"},
                                           {"content": "New", "status": "done"}]}, "1"))
    st["todos"] = [{"id": "old", "content": "Old", "status": "done"}]
    out = await node(st, CFG)
    assert [(e, d["task_subject"]) for e, d in seen] == [("task_created", "New"), ("task_completed", "New")]
    assert len(out.update["todos"].todos) == 2


async def test_task_created_does_not_refire_for_a_task_an_earlier_call_of_the_round_made():
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tasks.tools import make_todo_tools

    seen.clear()
    write, update = make_todo_tools()
    reg = MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: f"tasks:{n}", source_of=lambda q: "local")
    node = make_dynamic_tool_node([write, update], [], reg, runner=_runner(task_created__a="_rec"))
    first = {"todos": [{"id": "a", "content": "A"}]}
    second = {"todos": [{"id": "a", "content": "A"}, {"id": "b", "content": "B"}]}
    await node(_state(("write_todos", first, "1"), ("write_todos", second, "2")), CFG)
    assert [d["task_subject"] for e, d in seen if e == "task_created"] == ["A", "B"]


async def test_task_reason_is_sanitized_and_capped():
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tasks.tools import make_todo_tools

    write, update = make_todo_tools()
    reg = MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: f"tasks:{n}", source_of=lambda q: "local")
    node = make_dynamic_tool_node([write, update], [], reg, runner=_runner(task_created__a="_rude_block"))
    out = await node(_state(("write_todos", {"todos": [{"content": "A"}]}, "1")), CFG)
    text = out.update["messages"][0].content
    assert "was rejected by a hook: " in text  # the guard below is exercised, not skipped
    assert "\x1b" not in text and "‮" not in text and len(text) < 600


async def test_task_hook_crash_leaves_the_update_alone():
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tasks.tools import make_todo_tools

    write, update = make_todo_tools()
    reg = MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: f"tasks:{n}", source_of=lambda q: "local")
    node = make_dynamic_tool_node([write, update], [], reg, runner=_runner(task_created__a="_boom"))
    out = await node(_state(("write_todos", {"todos": [{"content": "A"}]}, "1")), CFG)
    assert [t["content"] for t in out.update["todos"].todos] == ["A"]
