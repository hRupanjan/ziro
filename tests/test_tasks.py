"""Tests for the F08 Task Execution (Todo List) feature.

Covers: the replace-by-id reducer (`_merge_todos` / `ReplaceTodos`), the
`write_todos` / `update_todo` tools, `render_todos` (incl. size caps), prompt
injection in the agent node, and persistence across a checkpoint resume.
"""

from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command


# ---------------------------------------------------------------------------
# Reducer: _merge_todos / ReplaceTodos
# ---------------------------------------------------------------------------

def test_replace_todos_returns_list_verbatim():
    from ziro.tasks.reducer import ReplaceTodos, _merge_todos

    new = ReplaceTodos([{"id": "t1", "content": "a", "status": "pending"}])
    out = _merge_todos([{"id": "old"}], new)
    assert out == [{"id": "t1", "content": "a", "status": "pending"}]


def test_replace_todos_drops_items_without_id():
    from ziro.tasks.reducer import ReplaceTodos, _merge_todos

    new = ReplaceTodos([{"id": "t1", "content": "a"}, {"content": "no id"}])
    out = _merge_todos([], new)
    assert out == [{"id": "t1", "content": "a"}]


def test_merge_patches_only_matching_id_preserves_others_and_order():
    from ziro.tasks.reducer import _merge_todos

    old = [
        {"id": "t1", "content": "first", "status": "pending"},
        {"id": "t2", "content": "second", "status": "pending"},
    ]
    out = _merge_todos(old, [{"id": "t1", "status": "done"}])
    assert out == [
        {"id": "t1", "content": "first", "status": "done"},  # content preserved
        {"id": "t2", "content": "second", "status": "pending"},  # untouched
    ]
    # order preserved
    assert [t["id"] for t in out] == ["t1", "t2"]


def test_merge_appends_new_id():
    from ziro.tasks.reducer import _merge_todos

    old = [{"id": "t1", "content": "first"}]
    out = _merge_todos(old, [{"id": "t2", "content": "second"}])
    assert [t["id"] for t in out] == ["t1", "t2"]


def test_merge_insert_into_empty():
    from ziro.tasks.reducer import _merge_todos

    out = _merge_todos([], [{"id": "t1", "content": "first"}])
    assert out == [{"id": "t1", "content": "first"}]


def test_merge_ignores_patch_without_id():
    from ziro.tasks.reducer import _merge_todos

    old = [{"id": "t1", "content": "first"}]
    out = _merge_todos(old, [{"status": "done"}])
    assert out == old


def test_merge_does_not_mutate_old():
    from ziro.tasks.reducer import _merge_todos

    old = [{"id": "t1", "content": "first", "status": "pending"}]
    _merge_todos(old, [{"id": "t1", "status": "done"}])
    assert old == [{"id": "t1", "content": "first", "status": "pending"}]


def test_merge_preserves_reserved_fields_for_plan_09():
    from ziro.tasks.reducer import _merge_todos

    old = [{"id": "t1", "content": "c", "status": "pending"}]
    out = _merge_todos(old, [{"id": "t1", "status": "done", "result": "ok", "agent_id": "child"}])
    assert out[0]["result"] == "ok"
    assert out[0]["agent_id"] == "child"


# ---------------------------------------------------------------------------
# Tools: write_todos / update_todo
# ---------------------------------------------------------------------------

def _get_tools():
    from ziro.tasks.tools import make_todo_tools

    tools = {t.name: t for t in make_todo_tools()}
    return tools["write_todos"], tools["update_todo"]


def _invoke(tool, args, call_id="call-1", state=None):
    payload = {
        "type": "tool_call",
        "name": tool.name,
        "id": call_id,
        "args": {**args, "state": state or {}},
    }
    return tool.invoke(payload)


def test_write_todos_assigns_missing_ids():
    from ziro.tasks.reducer import ReplaceTodos

    write_todos, _ = _get_tools()
    cmd = _invoke(write_todos, {"todos": [{"content": "a"}, {"content": "b"}]})
    assert isinstance(cmd, Command)
    repl = cmd.update["todos"]
    assert isinstance(repl, ReplaceTodos)
    ids = [t["id"] for t in repl.todos]
    assert all(ids)
    assert len(set(ids)) == 2  # unique


def test_write_todos_normalizes_bad_status():
    write_todos, _ = _get_tools()
    cmd = _invoke(write_todos, {"todos": [{"content": "a", "status": "bogus"}]})
    assert cmd.update["todos"].todos[0]["status"] == "pending"


def test_write_todos_keeps_provided_id_and_status():
    write_todos, _ = _get_tools()
    cmd = _invoke(write_todos, {"todos": [{"id": "x1", "content": "a", "status": "in_progress"}]})
    item = cmd.update["todos"].todos[0]
    assert item["id"] == "x1"
    assert item["status"] == "in_progress"


def test_write_todos_unwraps_dollar_text_wrapped_items():
    """Streamed tool-call args can arrive as {"$text": '<the item JSON>'} instead
    of a parsed object. Those used to store blank todos — the sidebar showed
    "[x]" rows with no text."""
    write_todos, _ = _get_tools()
    cmd = _invoke(write_todos, {"todos": [
        {"$text": '\t{"content": "Research restaurants", "status": "done"}'},
        {"$text": '{"content": "Write the doc", "status": "in_progress"}'},
    ]})
    items = cmd.update["todos"].todos
    assert [t["content"] for t in items] == ["Research restaurants", "Write the doc"]
    assert [t["status"] for t in items] == ["done", "in_progress"]


def test_write_todos_refuses_a_plan_with_no_usable_content():
    write_todos, _ = _get_tools()
    cmd = _invoke(write_todos, {"todos": [{"status": "done"}, {"$text": "not json"}]})
    assert "todos" not in cmd.update            # nothing blank was stored
    msg = cmd.update["messages"][0]
    assert msg.status == "error"
    assert "content" in msg.content


def test_write_todos_skips_blank_items_but_keeps_the_good_ones():
    write_todos, _ = _get_tools()
    cmd = _invoke(write_todos, {"todos": [{"content": "a"}, {"status": "done"}]})
    assert [t["content"] for t in cmd.update["todos"].todos] == ["a"]
    assert "Skipped 1" in cmd.update["messages"][0].content


def test_write_todos_acks_tool_call_id():
    write_todos, _ = _get_tools()
    cmd = _invoke(write_todos, {"todos": [{"content": "a"}]}, call_id="abc")
    msgs = cmd.update["messages"]
    assert len(msgs) == 1
    assert isinstance(msgs[0], ToolMessage)
    assert msgs[0].tool_call_id == "abc"


def test_update_todo_known_id_returns_single_patch():
    _, update_todo = _get_tools()
    state = {"todos": [{"id": "t1", "content": "a", "status": "pending"}]}
    cmd = _invoke(update_todo, {"id": "t1", "status": "done"}, call_id="c2", state=state)
    assert isinstance(cmd, Command)
    patch = cmd.update["todos"]
    assert patch == [{"id": "t1", "status": "done"}]
    assert cmd.update["messages"][0].tool_call_id == "c2"


def test_update_todo_unknown_id_errors_no_todos_update():
    _, update_todo = _get_tools()
    state = {"todos": [{"id": "t1", "content": "a"}]}
    cmd = _invoke(update_todo, {"id": "nope", "status": "done"}, call_id="c3", state=state)
    assert isinstance(cmd, Command)
    assert "todos" not in cmd.update
    msg = cmd.update["messages"][0]
    assert msg.status == "error"
    assert msg.tool_call_id == "c3"


def test_update_todo_unknown_id_lists_valid_ids():
    """Regression: a model that guesses/hallucinates a stale id must see the
    REAL current ids in the error so it can self-correct next call, instead of
    being told only to re-run write_todos (observed looping on the same wrong
    id until the graph recursion limit killed the turn)."""
    _, update_todo = _get_tools()
    state = {"todos": [{"id": "t1-abcd", "content": "a"}, {"id": "t2-wxyz", "content": "b"}]}
    cmd = _invoke(update_todo, {"id": "t1-e82b", "status": "done"}, state=state)
    text = cmd.update["messages"][0].content
    assert "t1-abcd" in text
    assert "t2-wxyz" in text


def test_update_todo_unknown_id_no_plan_yet_says_so():
    _, update_todo = _get_tools()
    cmd = _invoke(update_todo, {"id": "t1", "status": "done"}, state={"todos": []})
    text = cmd.update["messages"][0].content
    assert "write_todos" in text


def test_update_todo_normalizes_bad_status():
    _, update_todo = _get_tools()
    state = {"todos": [{"id": "t1", "content": "a"}]}
    cmd = _invoke(update_todo, {"id": "t1", "status": "bogus"}, state=state)
    assert cmd.update["todos"][0]["status"] == "pending"


# ---------------------------------------------------------------------------
# DynamicToolNode — multiple Command updates to the same state key in one batch
# ---------------------------------------------------------------------------

def test_tool_node_merges_two_update_todos_in_one_batch():
    """Two update_todo calls in a single AI message must BOTH be applied.

    Repro of the test-62 bug: the model marked t1 and t2 done in one assistant
    turn. The tool node collected each Command's ``todos`` update by last-write-
    wins per key, so t1's patch was clobbered by t2's and only t2 reached the
    reducer (t1 stayed in_progress). The combined update must carry both patches
    so ``_merge_todos`` flips both.
    """
    import asyncio

    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.messages.tool import tool_call
    from langgraph.types import Command

    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tasks.reducer import _merge_todos
    from ziro.tasks.tools import make_todo_tools
    from ziro.tools.registry import ToolRegistry

    reg = ToolRegistry()
    for t in make_todo_tools():
        reg.register(t, "tasks")

    node = make_dynamic_tool_node(core_tools=[], meta_tools=[], registry=reg)

    todos = [
        {"id": "t1", "content": "Search", "status": "in_progress"},
        {"id": "t2", "content": "Report", "status": "pending"},
    ]
    ai_msg = AIMessage(
        content="done",
        tool_calls=[
            tool_call(name="update_todo", args={"id": "t1", "status": "done"}, id="c1"),
            tool_call(name="update_todo", args={"id": "t2", "status": "done"}, id="c2"),
        ],
    )
    state = {
        "messages": [HumanMessage(content="hi"), ai_msg],
        "active_tools": ["tasks:update_todo"],
        "todos": todos,
    }
    result = asyncio.run(node(state, {"configurable": {}}))
    assert isinstance(result, Command)

    # Apply the combined update through the real reducer, as LangGraph would.
    merged = _merge_todos(todos, result.update["todos"])
    by_id = {t["id"]: t["status"] for t in merged}
    assert by_id["t1"] == "done"  # BUG: was "in_progress" — t1 patch clobbered
    assert by_id["t2"] == "done"


# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------

def test_render_empty_returns_blank():
    from ziro.tasks.render import render_todos

    assert render_todos([]) == ""


def test_render_status_glyphs():
    from ziro.tasks.render import render_todos

    out = render_todos([
        {"id": "t1", "content": "todo", "status": "pending"},
        {"id": "t2", "content": "doing", "status": "in_progress"},
        {"id": "t3", "content": "did", "status": "done"},
        {"id": "t4", "content": "skip", "status": "cancelled"},
    ])
    assert "[ ]" in out
    assert "[~]" in out
    assert "[x]" in out
    assert "[-]" in out
    assert "doing" in out


def test_render_shows_result_for_done():
    from ziro.tasks.render import render_todos

    out = render_todos([{"id": "t1", "content": "x", "status": "done", "result": "shipped it"}])
    assert "shipped it" in out


def test_render_max_items_cap():
    from ziro.tasks.render import render_todos

    todos = [{"id": f"t{i}", "content": f"c{i}", "status": "pending"} for i in range(10)]
    out = render_todos(todos, max_items=3)
    assert "+7 more" in out


def test_render_max_chars_cap():
    from ziro.tasks.render import render_todos

    todos = [{"id": f"t{i}", "content": "x" * 100, "status": "pending"} for i in range(50)]
    out = render_todos(todos, max_chars=200)
    assert len(out) <= 200 + len("\n... (todo list truncated)")
    assert "truncated" in out


# ---------------------------------------------------------------------------
# Prompt injection (agent node)
# ---------------------------------------------------------------------------

def _build_node(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    from ziro.tools.registry import ToolRegistry
    import ziro.graph.nodes as nodes_mod

    store = InMemoryStore()
    fake_llm = MagicMock()
    fake_llm.bind_tools.return_value = fake_llm
    # apply_retry() wraps the bound LLM via .with_retry(); keep object identity so
    # the asserted .invoke is the one actually called.
    fake_llm.with_retry.return_value = fake_llm
    fake_llm.invoke.return_value = AIMessage(content="ok")
    registry = ToolRegistry()
    node = nodes_mod.make_agent_node(fake_llm, registry, [], [], store)
    return node, fake_llm


def test_agent_node_injects_todo_block(monkeypatch, tmp_path):
    node, fake_llm = _build_node(monkeypatch, tmp_path)
    state = {
        "messages": [HumanMessage(content="hi")],
        "active_tools": [],
        "todos": [{"id": "t1", "content": "Learn chords", "status": "in_progress"}],
    }
    node(state, {"configurable": {"user_id": "u"}})
    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    assert "## Current task plan" in system_msg.content
    assert "Learn chords" in system_msg.content


def test_agent_node_no_todo_block_when_empty(monkeypatch, tmp_path):
    node, fake_llm = _build_node(monkeypatch, tmp_path)
    state = {"messages": [HumanMessage(content="hi")], "active_tools": [], "todos": []}
    node(state, {"configurable": {"user_id": "u"}})
    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    assert "## Current task plan" not in system_msg.content


def test_agent_node_todo_block_size_capped(monkeypatch, tmp_path):
    """A runaway plan must not blow up the system prompt unboundedly."""
    node, fake_llm = _build_node(monkeypatch, tmp_path)
    todos = [{"id": f"t{i}", "content": "x" * 300, "status": "pending"} for i in range(200)]
    state = {"messages": [HumanMessage(content="hi")], "active_tools": [], "todos": todos}
    node(state, {"configurable": {"user_id": "u"}})
    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    # render cap (max_chars=2000) engages: truncation marker present and the prompt
    # is far smaller than the naive 200*300 = 60k chars of unrendered todos.
    assert "(todo list truncated)" in system_msg.content
    assert len(system_msg.content) < 20000


# ---------------------------------------------------------------------------
# Bootstrap registration
# ---------------------------------------------------------------------------

def test_bootstrap_registers_todo_tools_under_tasks_ns():
    from ziro.tools.bootstrap import build_local_registry

    reg = build_local_registry(InMemoryStore())
    assert "tasks:write_todos" in reg._tools
    assert "tasks:update_todo" in reg._tools


# ---------------------------------------------------------------------------
# Persistence across checkpoint resume
# ---------------------------------------------------------------------------

def test_todos_survive_checkpoint_resume(monkeypatch, tmp_path):
    """A minimal StateGraph using AgentState + the dev in-memory saver must
    restore `state["todos"]` on resume of the same thread (same path the real
    checkpointer takes)."""
    monkeypatch.chdir(tmp_path)
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import START, StateGraph

    from ziro.graph.state import AgentState
    from ziro.tasks.reducer import ReplaceTodos

    def writer(state: AgentState):
        return {"todos": ReplaceTodos([{"id": "t1", "content": "plan", "status": "pending"}])}

    def patcher(state: AgentState):
        return {"todos": [{"id": "t1", "status": "done", "result": "finished"}]}

    saver = InMemorySaver()
    g1 = StateGraph(AgentState)
    g1.add_node("writer", writer)
    g1.add_edge(START, "writer")
    app1 = g1.compile(checkpointer=saver)

    cfg = {"configurable": {"thread_id": "th1"}}
    app1.invoke({"messages": []}, cfg)

    # resume on the same thread, patch one field by id
    g2 = StateGraph(AgentState)
    g2.add_node("patcher", patcher)
    g2.add_edge(START, "patcher")
    app2 = g2.compile(checkpointer=saver)
    app2.invoke({"messages": []}, cfg)

    snap = app2.get_state(cfg)
    todos = snap.values["todos"]
    assert len(todos) == 1
    assert todos[0]["id"] == "t1"
    assert todos[0]["status"] == "done"
    assert todos[0]["result"] == "finished"
    assert todos[0]["content"] == "plan"  # replace-by-id preserved content across resume
