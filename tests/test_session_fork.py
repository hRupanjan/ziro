"""F44 Part A: session fork (fork points, fork_thread, shared state)."""
from __future__ import annotations

import re

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from ziro.graph.state import MONITOR_WAKE, STOP_CONTINUE_TAG, AgentState
from ziro.state.fork import (
    ForkPoint,
    ForkRefused,
    fork_notice,
    fork_points,
    fork_thread,
    mark_unavailable,
    resolve_fork_target,
)
from ziro.state.snapshot import latest_messages, latest_values, thread_config
from ziro.state.threads_index import load_index, record_turn


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    """Keep threads.json / media / checkpoints out of the real workspace."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))


def _tiny_graph(saver, *, ids_from_humans: bool = False):
    """respond -> post: ``post`` writes a later checkpoint that still ends on the reply.
    ``ids_from_humans``: reply ``ai-<n>`` answers ``h-<n>``, so a fork's new replies never reuse an id."""

    def _n(state) -> int:
        return sum(1 for m in state["messages"] if m.type == "human")

    def respond(state):
        n = state["messages"][-1].id.removeprefix("h-") if ids_from_humans else _n(state)
        return {"messages": [AIMessage(f"re:{state['messages'][-1].content}", id=f"ai-{n}")]}

    def post(state):
        n = _n(state)
        return {"tool_permissions": [f"grant-{n}"], "running_summary": f"sum-{n}"}

    g = StateGraph(AgentState)
    g.add_node("respond", respond)
    g.add_node("post", post)
    g.add_edge(START, "respond")
    g.add_edge("respond", "post")
    g.add_edge("post", END)
    return g.compile(checkpointer=saver)


async def _turn(graph, tid: str, text: str, n: int) -> None:
    await graph.ainvoke({"messages": [HumanMessage(text, id=f"h-{n}")]}, {"configurable": {"thread_id": tid}})


def test_fork_points_number_turn_closing_replies():
    h1, ai1 = HumanMessage("q1", id="h1"), AIMessage("", id="a1", tool_calls=[{"id": "c1", "name": "t", "args": {}}])
    msgs = [h1, ai1, ToolMessage("r", tool_call_id="c1", id="t1"), AIMessage("ans1", id="a2"),
            HumanMessage("q2", id="h2"), AIMessage("ans2", id="a3")]
    assert [(p.n, p.message_id, p.preview) for p in fork_points(msgs)] == [(1, "a2", "ans1"), (2, "a3", "ans2")]


def test_fork_points_skip_mid_turn_replies():
    # reply followed by a Stop-hook continuation or a reprompt nudge is mid-turn
    msgs = [HumanMessage("q", id="h"), AIMessage("x", id="a1"),
            HumanMessage("go on", id="s", additional_kwargs={STOP_CONTINUE_TAG: True}), AIMessage("y", id="a2")]
    assert [p.message_id for p in fork_points(msgs)] == ["a2"]


def test_fork_points_monitor_wake_closes_previous_turn():
    msgs = [HumanMessage("q", id="h"), AIMessage("x", id="a1"),
            HumanMessage("out", id="w", additional_kwargs={MONITOR_WAKE: True}), AIMessage("y", id="a2")]
    assert [p.message_id for p in fork_points(msgs)] == ["a1", "a2"]


def test_fork_points_empty():
    assert fork_points([]) == [] and fork_points([HumanMessage("q", id="h")]) == []


def test_resolve_fork_target():
    pts = [ForkPoint(1, "a", "x"), ForkPoint(2, "b", "y")]
    assert resolve_fork_target(pts, None) == "b" and resolve_fork_target(pts, 1) == "a"
    with pytest.raises(ForkRefused, match=r"^No agent reply 3: pick 1-2\.$"):
        resolve_fork_target(pts, 3)
    with pytest.raises(ForkRefused, match="Nothing to fork yet: this thread has no agent reply."):
        resolve_fork_target([], None)


def test_fork_notice_text():
    assert fork_notice("s1", "n1") == "Forked s1 to n1. Return to the original with /thread s1."


async def test_latest_values_none_for_unknown_thread():
    assert await latest_values(MemorySaver(), "nope") is None


# ---- Task A3: fork_thread ----------------------------------------------------


async def _history(saver, tid: str) -> list[tuple[str, list[str]]]:
    return [(t.checkpoint["id"], [m.id for m in t.checkpoint["channel_values"].get("messages", [])])
            async for t in saver.alist(thread_config(tid))]


async def _fork_msgs(saver, tid: str) -> list[BaseMessage]:
    return await latest_messages(saver, tid) or []


async def test_fork_at_latest_copies_messages_and_original_unchanged():
    saver = MemorySaver()
    graph = _tiny_graph(saver)
    await _turn(graph, "t", "q1", 1)
    before = await _history(saver, "t")
    new = await fork_thread("t", checkpointer=saver)
    assert re.fullmatch(r"[0-9a-f]{32}", new)
    assert [m.id for m in await _fork_msgs(saver, new)] == ["h-1", "ai-1"]
    await _turn(graph, new, "q2", 2)
    assert await _history(saver, "t") == before


async def test_fork_at_n_drops_later_messages_and_keeps_state_at_that_point():
    saver = MemorySaver()
    graph = _tiny_graph(saver)
    await _turn(graph, "t", "q1", 1)
    await _turn(graph, "t", "q2", 2)
    new = await fork_thread("t", at_message_id="ai-1", checkpointer=saver)
    values = await latest_values(saver, new) or {}
    assert [m.id for m in values["messages"]] == ["h-1", "ai-1"]
    assert values["tool_permissions"] == ["grant-1"] and values["running_summary"] == "sum-1"


async def test_fork_takes_latest_checkpoint_ending_on_reply():
    saver = MemorySaver()
    await _turn(_tiny_graph(saver), "t", "q1", 1)
    new = await fork_thread("t", checkpointer=saver)
    assert (await latest_values(saver, new) or {})["running_summary"] == "sum-1"


async def test_fork_skips_next_turn_input_checkpoint():
    saver = MemorySaver()
    graph = _tiny_graph(saver)
    await _turn(graph, "t", "q1", 1)
    await _turn(graph, "t", "q2", 2)
    new = await fork_thread("t", at_message_id="ai-1", checkpointer=saver)
    assert "__start__" not in (await latest_values(saver, new) or {})
    await _turn(graph, new, "q3", 3)
    assert [m.content for m in await _fork_msgs(saver, new)] == ["q1", "re:q1", "q3", "re:q3"]


async def test_fork_metadata_marks_fork():
    saver = MemorySaver()
    await _turn(_tiny_graph(saver), "t", "q1", 1)
    new = await fork_thread("t", checkpointer=saver)
    tup = await saver.aget_tuple(thread_config(new))
    assert tup is not None
    assert tup.metadata["source"] == "fork"
    assert tup.metadata["forked_from"] == {"thread": "t", "message_id": "ai-1"}


async def _all_checkpoints(saver) -> int:
    return len([t async for t in saver.alist(None)])


async def test_fork_refuses_user_message_and_mid_turn_targets():
    saver = MemorySaver()
    graph = _tiny_graph(saver)
    await _turn(graph, "t", "q1", 1)
    msg = r"^That message is not an agent reply that ends a turn\. Fork from replies 1-1 \(/fork pick lists them\)\.$"
    count = await _all_checkpoints(saver)
    with pytest.raises(ForkRefused, match=msg):
        await fork_thread("t", at_message_id="h-1", checkpointer=saver)
    assert await _all_checkpoints(saver) == count
    await graph.aupdate_state(
        {"configurable": {"thread_id": "t"}},
        {"messages": [AIMessage("", id="tc", tool_calls=[{"id": "c1", "name": "t", "args": {}}]),
                      ToolMessage("r", tool_call_id="c1", id="tr"), AIMessage("done", id="ai-x")]},
        as_node="respond",
    )
    count = await _all_checkpoints(saver)
    with pytest.raises(ForkRefused, match=msg):
        await fork_thread("t", at_message_id="tc", checkpointer=saver)
    assert await _all_checkpoints(saver) == count
    assert load_index() == {}


async def test_fork_refuses_empty_and_unknown_threads():
    saver = MemorySaver()
    with pytest.raises(ForkRefused, match=r"^No saved conversation for thread nope\.$"):
        await fork_thread("nope", checkpointer=saver)
    g = StateGraph(AgentState)
    g.add_node("noop", lambda s: {})
    g.add_edge(START, "noop")
    g.add_edge("noop", END)
    await g.compile(checkpointer=saver).ainvoke({"messages": [HumanMessage("q", id="h")]},
                                                {"configurable": {"thread_id": "h"}})
    with pytest.raises(ForkRefused, match=r"^Nothing to fork yet: this thread has no agent reply\.$"):
        await fork_thread("h", checkpointer=saver)


async def test_fork_refuses_when_no_checkpoint_ends_on_reply():
    saver = MemorySaver()
    graph = _tiny_graph(saver)
    await _turn(graph, "t", "q1", 1)
    await _turn(graph, "t", "q2", 2)
    newest = max(saver.storage["t"][""])
    saver.storage["t"][""] = {newest: saver.storage["t"][""][newest]}
    with pytest.raises(ForkRefused, match=r"^No saved checkpoint ends on that reply \(its history was cleared\)\.$"):
        await fork_thread("t", at_message_id="ai-1", checkpointer=saver)


async def test_fork_of_a_fork_at_an_inherited_reply_uses_the_source_checkpoint():
    """A fork holds one copied checkpoint, so its earlier replies resolve through its ancestors (#223)."""
    saver = MemorySaver()
    graph = _tiny_graph(saver)
    await _turn(graph, "t", "q1", 1)
    await _turn(graph, "t", "q2", 2)
    f1 = await fork_thread("t", checkpointer=saver)
    f2 = await fork_thread(f1, checkpointer=saver)
    for tid in (f1, f2):
        new = await fork_thread(tid, at_message_id="ai-1", checkpointer=saver)
        values = await latest_values(saver, new) or {}
        assert [m.id for m in values["messages"]] == ["h-1", "ai-1"]
        assert values["tool_permissions"] == ["grant-1"] and values["running_summary"] == "sum-1"
        tup = await saver.aget_tuple(thread_config(new))
        assert tup is not None and tup.metadata["forked_from"] == {"thread": tid, "message_id": "ai-1"}
    assert load_index()[new]["forked_from"]["ancestors"] == ["t", f1, f2]


async def test_fork_of_a_fork_refuses_an_inherited_reply_once_its_source_is_deleted():
    from ziro.memory.checkpointer import delete_thread

    saver = MemorySaver()
    graph = _tiny_graph(saver)
    await _turn(graph, "t", "q1", 1)
    await _turn(graph, "t", "q2", 2)
    f1 = await fork_thread("t", checkpointer=saver)
    await delete_thread("t", checkpointer=saver)
    count = await _all_checkpoints(saver)
    msg = (r"^That reply is from before this thread was forked, and the thread it was copied from is no longer "
           r"saved\. Fork from a later reply\.$")
    with pytest.raises(ForkRefused, match=msg):
        await fork_thread(f1, at_message_id="ai-1", checkpointer=saver)
    assert await _all_checkpoints(saver) == count
    assert await fork_thread(f1, at_message_id="ai-2", checkpointer=saver)


async def test_mark_unavailable_flags_inherited_replies_of_a_deleted_original():
    """Only the replies ``fork_thread`` refuses as SOURCE_GONE are unavailable; a fork's own are not (#223)."""
    from ziro.memory.checkpointer import delete_thread

    saver = MemorySaver()
    graph = _tiny_graph(saver)
    await _turn(graph, "t", "q1", 1)
    await _turn(graph, "t", "q2", 2)
    f1 = await fork_thread("t", checkpointer=saver)
    await _turn(graph, f1, "q3", 3)
    msgs = await _fork_msgs(saver, f1)
    points = fork_points(msgs)
    marked = await mark_unavailable(points, f1, checkpointer=saver, messages=msgs)
    assert [p.available for p in marked] == [True, True, True]  # the original is still saved
    await delete_thread("t", checkpointer=saver)
    marked = await mark_unavailable(points, f1, checkpointer=saver, messages=msgs)
    assert [(p.message_id, p.available) for p in marked] == [("ai-1", False), ("ai-2", True), ("ai-3", True)]
    assert await mark_unavailable(points, "t", checkpointer=saver, messages=msgs) == points  # not a fork


async def _availability(saver, tid: str, msgs: list[BaseMessage] | None = None) -> list[tuple[str, bool]]:
    msgs = msgs if msgs is not None else await _fork_msgs(saver, tid)
    marked = await mark_unavailable(fork_points(msgs), tid, checkpointer=saver, messages=msgs)
    return [(p.message_id, p.available) for p in marked]


async def _refused_as_gone(saver, tid: str) -> list[tuple[str, bool]]:
    """What ``fork_thread`` itself says for each fork point: refused as SOURCE_GONE or not."""
    from ziro.memory.checkpointer import delete_thread
    from ziro.state.fork import SOURCE_GONE

    out = []
    for p in fork_points(await _fork_msgs(saver, tid)):
        try:
            await delete_thread(await fork_thread(tid, at_message_id=p.message_id, checkpointer=saver),
                                checkpointer=saver)
            out.append((p.message_id, True))
        except ForkRefused as e:
            out.append((p.message_id, str(e) != SOURCE_GONE))
    return out


async def test_mark_unavailable_reads_the_fork_lineage_from_the_index_not_the_checkpoints(monkeypatch):
    """A fork made now records which ancestor saved each inherited reply, so the picker reads no
    checkpoints: it matches what ``fork_thread`` refuses, through a middle fork and a fork made at an
    inherited reply (#223)."""
    from ziro.memory.checkpointer import delete_thread

    saver = MemorySaver()
    graph = _tiny_graph(saver, ids_from_humans=True)
    for n in (1, 2, 3):
        await _turn(graph, "t", f"q{n}", n)
    f1 = await fork_thread("t", at_message_id="ai-2", checkpointer=saver)
    await _turn(graph, f1, "q4", 4)
    f2 = await fork_thread(f1, checkpointer=saver)  # at ai-4, f1's own reply
    await _turn(graph, f2, "q5", 5)
    f3 = await fork_thread(f1, at_message_id="ai-1", checkpointer=saver)  # inherited: copied from t
    await _turn(graph, f3, "q6", 6)
    idx = load_index()
    assert idx[f1]["forked_from"]["lineage"] == [["t", "ai-2"]]
    assert idx[f2]["forked_from"]["lineage"] == [[f1, "ai-4"], ["t", "ai-2"]]
    assert idx[f3]["forked_from"]["lineage"] == [["t", "ai-1"]]

    await delete_thread("t", checkpointer=saver)
    expected = {f2: [("ai-1", False), ("ai-2", True), ("ai-4", True), ("ai-5", True)],
                f3: [("ai-1", True), ("ai-6", True)]}
    assert {tid: await _refused_as_gone(saver, tid) for tid in expected} == expected
    await delete_thread(f1, checkpointer=saver)
    expected[f2] = [("ai-1", False), ("ai-2", False), ("ai-4", True), ("ai-5", True)]
    assert await _refused_as_gone(saver, f2) == expected[f2]

    def _no_scan(*a, **k):
        raise AssertionError("the picker listed checkpoints")

    monkeypatch.setattr(saver, "alist", _no_scan)
    assert {tid: await _availability(saver, tid) for tid in expected} == expected
    # compaction dropped the oldest turns: a boundary no longer listed precedes every reply still listed
    msgs = await _fork_msgs(saver, f2)
    assert await _availability(saver, f2, msgs[2:]) == [("ai-2", False), ("ai-4", True), ("ai-5", True)]
    assert await _availability(saver, f2, msgs[4:]) == [("ai-4", True), ("ai-5", True)]


async def test_mark_unavailable_scans_checkpoints_for_a_fork_indexed_without_its_lineage():
    """A fork made before the lineage was recorded still gets the exact answer, from its checkpoints (#223)."""
    import json

    from ziro.memory.checkpointer import delete_thread
    from ziro.state.threads_index import index_path

    saver = MemorySaver()
    graph = _tiny_graph(saver, ids_from_humans=True)
    for n in (1, 2, 3):
        await _turn(graph, "t", f"q{n}", n)
    f1 = await fork_thread("t", at_message_id="ai-2", checkpointer=saver)
    await _turn(graph, f1, "q4", 4)
    f2 = await fork_thread(f1, checkpointer=saver)
    idx = load_index()
    for tid in (f1, f2):
        del idx[tid]["forked_from"]["lineage"]
    index_path().write_text(json.dumps(idx))
    f3 = await fork_thread(f2, checkpointer=saver)  # from a fork without lineage: none recorded either
    assert "lineage" not in load_index()[f3]["forked_from"]
    await delete_thread("t", checkpointer=saver)
    assert await _availability(saver, f2) == [("ai-1", False), ("ai-2", True), ("ai-4", True)]
    assert await _availability(saver, f3) == [("ai-1", False), ("ai-2", True), ("ai-4", True)]


def test_resolve_fork_target_refuses_unavailable_points():
    pts = [ForkPoint(1, "a", "x", available=False), ForkPoint(2, "b", "y"), ForkPoint(3, "c", "z", available=False)]
    assert resolve_fork_target(pts, None) == "b"  # the latest one that can be forked
    with pytest.raises(ForkRefused, match=r"^That reply is from before this thread was forked"):
        resolve_fork_target(pts, 1)
    gone = [ForkPoint(1, "a", "x", available=False)]
    with pytest.raises(ForkRefused, match=r"^No reply here can be forked: .*the original chat was deleted\.$"):
        resolve_fork_target(gone, None)


async def test_fork_of_a_fork_at_an_inherited_reply_keeps_only_that_replys_runs_and_media(tmp_path, monkeypatch):
    """The new fork sees the runs and media at that reply, never the source's or the middle fork's later
    ones, and deleting the middle fork then the source frees nothing it still points at (#223, #233)."""
    from langgraph.store.memory import InMemoryStore

    from ziro.io import media_store
    from ziro.memory.checkpointer import delete_thread
    from ziro.subagents.orchestrator import load_transcript

    monkeypatch.setattr(media_store, "media_root", lambda: tmp_path / "data" / "media")
    key = media_store.put(b"PNG", ".png", "t")
    store = InMemoryStore()

    def respond(state):
        n = sum(1 for m in state["messages"] if m.type == "human")
        run = state["messages"][-1].additional_kwargs["run"]
        return {"messages": [AIMessage("ok", id=f"ai-{n}")], "subagent_runs": [{"run_id": run, "agent_id": "scout"}]}

    g = StateGraph(AgentState)
    g.add_node("respond", respond)
    g.add_edge(START, "respond")
    g.add_edge("respond", END)
    graph = g.compile(checkpointer=MemorySaver())
    saver = graph.checkpointer

    async def turn(tid: str, n: int, run: str, content: str | list[str | dict] = "q") -> None:
        store.put(("subagent_runs", tid), run, {"transcript": run})
        msg = HumanMessage(content, id=f"h-{n}", additional_kwargs={"run": run})
        await graph.ainvoke({"messages": [msg]}, {"configurable": {"thread_id": tid}})

    await turn("t", 1, "t::sub::scout::1", [{"type": "text", "text": "look"}, {"type": "image", "media_key": key}])
    await turn("t", 2, "t::sub::scout::2")
    f1 = await fork_thread("t", checkpointer=saver)
    await turn(f1, 3, f"{f1}::sub::scout::1")
    new = await fork_thread(f1, at_message_id="ai-1", checkpointer=saver)
    ledger = [r["run_id"] for r in (await latest_values(saver, new) or {})["subagent_runs"]]
    assert ledger == ["t::sub::scout::1"]
    cfg = {"configurable": {"thread_id": new}}
    for run in ("t::sub::scout::2", f"{f1}::sub::scout::1"):
        assert load_transcript(store, cfg, run, 1000, ledger) == f"No transcript found for run_id '{run}'."

    await delete_thread(f1, checkpointer=saver, store=store)
    await delete_thread("t", checkpointer=saver, store=store)
    assert load_transcript(store, cfg, "t::sub::scout::1", 1000, ledger) == "t::sub::scout::1"
    assert media_store.get(key) == b"PNG"
    await delete_thread(new, checkpointer=saver, store=store)
    assert media_store.get(key) is None  # the last reader is gone: freed, not leaked


async def test_fork_of_a_fork_reports_an_inherited_reply_whose_turn_did_not_settle():
    """A reply the source stopped on before its final checks is refused as unsettled, as on the source."""
    saver = MemorySaver()
    calls = 0

    def respond(state):
        return {"messages": [AIMessage("ok", id=f"ai-{sum(1 for m in state['messages'] if m.type == 'human')}")]}

    def post(state):
        nonlocal calls
        calls += 1
        if calls == 1:  # turn 1 stops after its reply, before its final checks
            raise RuntimeError("stopped")
        return {}

    g = StateGraph(AgentState)
    g.add_node("respond", respond)
    g.add_node("post", post)
    g.add_edge(START, "respond")
    g.add_edge("respond", "post")
    g.add_edge("post", END)
    graph = g.compile(checkpointer=saver)
    with pytest.raises(RuntimeError):
        await _turn(graph, "t", "q1", 1)
    await _turn(graph, "t", "q2", 2)
    f1 = await fork_thread("t", checkpointer=saver)
    with pytest.raises(ForkRefused, match="did not settle"):
        await fork_thread("t", at_message_id="ai-1", checkpointer=saver)
    with pytest.raises(ForkRefused, match="did not settle"):
        await fork_thread(f1, at_message_id="ai-1", checkpointer=saver)


async def test_fork_copies_index_entry():
    saver = MemorySaver()
    graph = _tiny_graph(saver)
    await _turn(graph, "t", "q1", 1)
    record_turn("t", "u1", "default", "q1")
    await _turn(graph, "t", "q2", 2)
    new = await fork_thread("t", at_message_id="ai-1", name="exp", checkpointer=saver)
    entry = load_index()[new]
    assert entry["title"] == "exp" and entry["forked_from"]["message_id"] == "ai-1"


# ---- Task A4: shared media and subagent transcripts --------------------------


def test_copied_subagent_ref_resolves_transcript():
    from langgraph.store.memory import InMemoryStore

    from ziro.state.threads_index import fork_entry
    from ziro.subagents.orchestrator import load_transcript

    store = InMemoryStore()
    store.put(("subagent_runs", "src"), "src::sub::scout::1", {"transcript": "child said hi"})
    fork_entry("src", "f1", title=None, message_id="m")
    assert load_transcript(store, {"configurable": {"thread_id": "f1"}}, "src::sub::scout::1", 1000, {"src::sub::scout::1"}) == "child said hi"


def test_transcript_resolves_past_a_deleted_middle_fork():
    """src -> a -> b, then a is deleted: b still reads src's transcript through its stored ancestors (#223)."""
    from langgraph.store.memory import InMemoryStore

    from ziro.state.threads_index import delete_entry, fork_entry
    from ziro.subagents.orchestrator import load_transcript

    store = InMemoryStore()
    store.put(("subagent_runs", "src"), "src::sub::scout::1", {"transcript": "child said hi"})
    fork_entry("src", "a", title=None, message_id="m1")
    fork_entry("a", "b", title=None, message_id="m2")
    delete_entry("a")
    assert load_transcript(store, {"configurable": {"thread_id": "b"}}, "src::sub::scout::1", 1000, {"src::sub::scout::1"}) == "child said hi"


async def test_fork_reads_only_subagent_transcripts_from_before_its_fork_point():
    """Run ids are sequential, so a fork could guess the source's later runs; it sees only the runs
    its copied ledger holds (the ones that existed at the fork point) (#223)."""
    from types import SimpleNamespace

    from langgraph.store.memory import InMemoryStore

    from ziro.state.threads_index import fork_entry
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.tool import make_subagent_tools

    store = InMemoryStore()
    store.put(("subagent_runs", "src"), "src::sub::scout::1", {"transcript": "before the fork"})
    fork_entry("src", "f1", title=None, message_id="m")
    store.put(("subagent_runs", "src"), "src::sub::scout::2", {"transcript": "after the fork"})
    tool = next(t for t in make_subagent_tools(SimpleNamespace(store=store), SpawnPolicy())
                if t.name == "get_subagent_transcript")
    fork_state = {"messages": [], "subagent_runs": [{"run_id": "src::sub::scout::1", "agent_id": "scout"}]}
    cfg = {"configurable": {"thread_id": "f1"}}

    async def read(run_id: str) -> str:
        return await tool.ainvoke({"run_id": run_id, "state": fork_state}, config=cfg)

    assert await read("src::sub::scout::1") == "before the fork"
    assert await read("src::sub::scout::2") == "No transcript found for run_id 'src::sub::scout::2'."


async def test_image_in_copied_message_loads_after_original_deleted(tmp_path, monkeypatch):
    from ziro.io import media_store
    from ziro.memory.checkpointer import delete_thread

    monkeypatch.setattr(media_store, "media_root", lambda: tmp_path / "data" / "media")
    key = media_store.put(b"PNG", ".png", "t")
    saver = MemorySaver()
    graph = _tiny_graph(saver)
    await graph.ainvoke({"messages": [HumanMessage([{"type": "text", "text": "look"},
                                                    {"type": "image", "media_key": key}], id="h-1")]},
                        {"configurable": {"thread_id": "t"}})
    new = await fork_thread("t", checkpointer=saver)
    await delete_thread("t", checkpointer=saver)
    content = (await _fork_msgs(saver, new))[0].content
    copied = next(b["media_key"] for b in content if isinstance(b, dict) and "media_key" in b)
    assert media_store.get(copied) == b"PNG"


async def test_fork_refuses_a_reply_whose_turn_has_not_settled():
    """A reply checkpointed before output_guard/memory_post ran (a turn still running elsewhere, or
    stopped mid-way) is not a settled state: output_guard may yet withhold it. Nothing is written."""
    saver = MemorySaver()
    graph = _tiny_graph(saver)
    await _turn(graph, "t", "q1", 1)
    await graph.aupdate_state({"configurable": {"thread_id": "t"}},
                              {"messages": [HumanMessage("q2", id="h-2"), AIMessage("raw", id="ai-2")]},
                              as_node="respond")  # post (the post-turn node) is still pending
    count = await _all_checkpoints(saver)
    # no turn is running here (it stopped before post), so the refusal must not say "wait" (#223)
    with pytest.raises(ForkRefused, match=r"^That reply's turn did not settle \(it is still running or stopped "
                                          r"before its final checks\)\. Fork from an earlier reply\.$"):
        await fork_thread("t", checkpointer=saver)
    assert await _all_checkpoints(saver) == count and load_index() == {}
    new = await fork_thread("t", at_message_id="ai-1", checkpointer=saver)  # the settled earlier reply still forks
    assert [m.id for m in await _fork_msgs(saver, new)] == ["h-1", "ai-1"]


async def test_fork_drops_the_copy_when_the_index_write_fails(monkeypatch):
    import ziro.state.fork as fork_mod

    saver = MemorySaver()
    await _turn(_tiny_graph(saver), "t", "q1", 1)
    count = await _all_checkpoints(saver)

    def _boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(fork_mod, "fork_entry", _boom)
    with pytest.raises(OSError, match="disk full"):
        await fork_thread("t", checkpointer=saver)
    assert await _all_checkpoints(saver) == count


async def test_fork_refuses_a_subagent_thread():
    """``--fork-session a::sub::...`` made a top-level copy of a child's private run (#223)."""
    saver = MemorySaver()
    child = "src::sub::scout::1::m0"
    await _turn(_tiny_graph(saver), child, "q1", 1)
    count = await _all_checkpoints(saver)
    with pytest.raises(ForkRefused, match=r"^Thread src::sub::scout::1::m0 is a subagent run: only a "
                                          r"top-level conversation can be forked\.$"):
        await fork_thread(child, checkpointer=saver)
    assert await _all_checkpoints(saver) == count and load_index() == {}


# --- a fork racing a delete (#234) ----------------------------------------------------------------


async def test_fork_refused_when_source_deleted_midway(monkeypatch):
    from ziro.memory.checkpointer import delete_thread

    saver = MemorySaver()
    record_turn("t", "u1", "default", "hi")
    await _turn(_tiny_graph(saver), "t", "q", 1)
    real = saver.aput
    written: list[str] = []

    async def aput(config, *args):
        result = await real(config, *args)
        written.append(config["configurable"]["thread_id"])
        await delete_thread("t", checkpointer=saver)
        return result

    monkeypatch.setattr(saver, "aput", aput)
    with pytest.raises(ForkRefused, match="No saved conversation"):
        await fork_thread("t", checkpointer=saver)
    assert load_index() == {}
    assert written and await saver.aget_tuple(thread_config(written[0])) is None


async def test_delete_keeps_media_when_fork_lands_first(monkeypatch):
    from ziro.io import media_store
    from ziro.memory.checkpointer import delete_thread
    from ziro.state import threads_index

    saver = MemorySaver()
    record_turn("t", "u1", "default", "hi")
    media_store.put(b"x", ".png", "t")
    real = threads_index.delete_entry

    def fork_lands_first(thread_id):
        threads_index.fork_entry("t", "child", title=None, message_id="m", require_source=True)
        return real(thread_id)

    monkeypatch.setattr(threads_index, "delete_entry", fork_lands_first)
    assert await delete_thread("t", checkpointer=saver)
    assert list((media_store.media_root() / media_store.thread_dir("t")).iterdir())


async def test_fork_of_unindexed_thread_still_works():
    saver = MemorySaver()
    await _turn(_tiny_graph(saver), "sdk", "q", 1)
    new = await fork_thread("sdk", checkpointer=saver)
    assert load_index()[new]["forked_from"]["thread"] == "sdk"


async def test_delete_return_value_unchanged():
    from ziro.memory.checkpointer import delete_thread

    saver = MemorySaver()
    record_turn("t", "u1", "default", "hi")
    assert await delete_thread("t", checkpointer=saver) is True
    assert await delete_thread("t", checkpointer=saver) is False
