"""#241: ``RetainingSqliteSaver`` drops a turn's intermediate checkpoints once the next turn starts,
deletes subagent children with their parent, and sweeps + VACUUMs an older DB once."""
from __future__ import annotations

import sqlite3
from typing import Annotated, TypedDict

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt


class S(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]


def _graph(saver, *, ask: bool = False):
    n = {"i": 0}

    def step(name):
        def node(state):
            n["i"] += 1
            return {"messages": [AIMessage(f"{name} {n['i']}", id=f"{name}-{n['i']}",
                                           tool_calls=[{"id": f"c{n['i']}", "name": "t", "args": {}}])]}
        return node

    def reply(state):
        if ask:
            interrupt("approve?")
        n["i"] += 1
        return {"messages": [AIMessage(f"reply {n['i']}", id=f"reply-{n['i']}")]}

    g = StateGraph(S)
    g.add_node("a", step("a"))
    g.add_node("b", step("b"))
    g.add_node("reply", reply)
    g.add_edge(START, "a")
    g.add_edge("a", "b")
    g.add_edge("b", "reply")
    g.add_edge("reply", END)
    return g.compile(checkpointer=saver)


def _cfg(tid: str) -> dict:
    return {"configurable": {"thread_id": tid}}


def _rows(db, tid: str) -> int:
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT count(*) FROM checkpoints WHERE thread_id = ?", (tid,)).fetchone()[0]
    finally:
        con.close()


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    return tmp_path


def _db():
    from ziro.core.paths import resolve_workspace_data_dir

    return resolve_workspace_data_dir() / "checkpoints.db"


async def _turn(graph, tid: str, text: str) -> None:
    await graph.ainvoke({"messages": [HumanMessage(text, id=f"h-{text}")]}, _cfg(tid))


async def test_each_turn_keeps_only_its_end_and_every_reply_still_forks(ws):
    from ziro.memory.checkpointer import get_checkpointer
    from ziro.state.fork import fork_points, fork_thread

    async with get_checkpointer() as cp:
        graph = _graph(cp)
        for t in ("one", "two", "three"):
            await _turn(graph, "t", t)
        # turns 1-2 keep their end; turn 3 (input, a, b, reply) waits for the next turn
        assert _rows(_db(), "t") == 2 + 5
        await _turn(graph, "t", "four")
        assert _rows(_db(), "t") == 3 + 5
        msgs = (await graph.aget_state(_cfg("t"))).values["messages"]
        points = fork_points(msgs)
        assert len(points) == 4
        for p in points:
            new = await fork_thread("t", at_message_id=p.message_id, checkpointer=cp)
            assert (await graph.aget_state(_cfg(new))).values["messages"][-1].id == p.message_id
        await _turn(graph, "t", "five")  # resume on the pruned thread
        assert (await graph.aget_state(_cfg("t"))).values["messages"][-1].type == "ai"


async def test_an_interrupted_turn_is_pruned_after_it_resumes(ws):
    from ziro.memory.checkpointer import get_checkpointer
    from ziro.state.fork import fork_points, fork_thread

    async with get_checkpointer() as cp:
        graph = _graph(cp, ask=True)
        await _turn(graph, "t", "one")
        await graph.ainvoke(Command(resume="yes"), _cfg("t"))
        await _turn(graph, "t", "two")
        await graph.ainvoke(Command(resume="yes"), _cfg("t"))
        await _turn(graph, "t", "three")  # the interrupt, and its resume, are steps of turns 1-2
        assert _rows(_db(), "t") == 2 + 4  # turn 3 stopped at the interrupt: input, a, b, reply
        msgs = (await graph.aget_state(_cfg("t"))).values["messages"]
        for p in fork_points(msgs):
            assert await fork_thread("t", at_message_id=p.message_id, checkpointer=cp)


async def test_delete_thread_takes_its_subagent_children_only(ws):
    from ziro.memory.checkpointer import get_checkpointer

    async with get_checkpointer() as cp:
        graph = _graph(cp)
        for tid in ("t", "t::sub::coder::1-abc::m0", "t::sub::coder::1-abc::m0::sub::x::1-d::m0", "tt",
                    "t:x", "u::sub::coder::1-abc::m0"):
            await _turn(graph, tid, "one")
        await cp.adelete_thread("t")
    con = sqlite3.connect(_db())
    left = {r[0] for r in con.execute("SELECT DISTINCT thread_id FROM checkpoints")}
    free = con.execute("PRAGMA freelist_count").fetchone()[0]
    con.close()
    assert left == {"tt", "t:x", "u::sub::coder::1-abc::m0"}
    assert free == 0  # the deleted rows' pages went back to the disk


async def test_a_new_db_gets_incremental_auto_vacuum(ws):
    from ziro.memory.checkpointer import SWEPT, get_checkpointer

    async with get_checkpointer() as cp:
        await _turn(_graph(cp), "t", "one")
    con = sqlite3.connect(_db())
    assert con.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    assert con.execute("PRAGMA user_version").fetchone()[0] == SWEPT
    con.close()


async def test_an_older_db_is_swept_and_vacuumed_once(ws):
    from ziro.memory.checkpointer import SWEPT, get_checkpointer
    from ziro.state.fork import fork_points, fork_thread

    db = _db()
    db.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(db)) as old:  # what an older ziro wrote
        graph = _graph(old)
        for t in ("one", "two", "three"):
            await _turn(graph, "t", t)
        await _turn(graph, "gone::sub::coder::1-abc::m0", "one")  # its parent was deleted
        await _turn(graph, "t::sub::coder::1-abc::m0", "one")
    assert _rows(db, "t") == 15
    async with get_checkpointer() as cp:
        assert _rows(db, "t") == 3  # each turn's end (the newest is turn 3's)
        assert _rows(db, "gone::sub::coder::1-abc::m0") == 0
        assert _rows(db, "t::sub::coder::1-abc::m0") == 1
        graph = _graph(cp)
        msgs = (await graph.aget_state(_cfg("t"))).values["messages"]
        for p in fork_points(msgs):
            assert await fork_thread("t", at_message_id=p.message_id, checkpointer=cp)
    con = sqlite3.connect(db)
    assert con.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    assert con.execute("PRAGMA user_version").fetchone()[0] == SWEPT
    con.close()
