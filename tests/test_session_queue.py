"""F58: the one session queue (``ziro.queue.session.SessionQueue``).

Offline and deterministic: no graph, no model, no TUI. Every ordering case here
is ported from the front-ends this queue replaces (``tests/test_queue.py``,
``tests/test_tui.py``, ``tests/test_instant_tui.py``,
``tests/test_monitor_wake.py``), so the swap in the later tasks cannot lose a
line, put a wake ahead of a typed line, or resurrect a settled steer.
"""

from __future__ import annotations

import subprocess
import sys
import threading

import pytest
from langchain_core.messages import HumanMessage

from ziro.graph.steer import Steer, SteerSource
from ziro.queue.session import CLASS_ORDER, SessionQueue, TurnSteers


# --------------------------------------------------------------------------- #
# Order: steers first, then typed lines, then re-invokes, then wakes; FIFO in a
# class (ported from the TUI drain, which ran lines, then re-invokes, then wakes)
# --------------------------------------------------------------------------- #
def test_class_order_and_fifo():
    q = SessionQueue()
    w = q.put("wake", HumanMessage("w"))
    r = q.put("reinvoke", HumanMessage("r"))
    m1 = q.put("message", "a")
    m2 = q.put("message", "b")
    upto = q.begin_drain()
    assert [q.pop_next(upto).id for _ in range(4)] == [m1.id, m2.id, r.id, w.id]


def test_fifo_within_a_class():
    """Three lines typed in order pop in order (the boot and mid-turn queues both
    relied on this)."""
    q = SessionQueue()
    ids = [q.put("message", text).id for text in ("first", "second", "third")]
    upto = q.begin_drain()
    assert [q.pop_next(upto).id for _ in range(3)] == ids


def test_inflight_fifo_and_depth():
    """The REPL's old ``InflightBuffer`` FIFO + depth case, ported to the queue."""
    q = SessionQueue(max_messages=8)
    assert q.count("message") == 0
    for text in ("m1", "m2", "m3"):
        assert q.put("message", text) is not None
    assert q.count("message") == 3
    pops = [q.pop_next(q.begin_drain()) for _ in range(3)]
    assert [item.payload for item in pops if item is not None] == ["m1", "m2", "m3"]
    assert q.count("message") == 0


def test_line_typed_mid_drain_waits_for_next_drain():
    """A drain is a snapshot: a line typed while it runs waits for the next one,
    so it cannot jump ahead of the re-invokes and wakes that drain already held."""
    q = SessionQueue()
    q.put("wake", HumanMessage("w"))
    upto = q.begin_drain()
    late = q.put("message", "late")
    assert q.pop_next(upto).kind == "wake" and q.pop_next(upto) is None
    assert q.pop_next(q.begin_drain()).id == late.id


def test_steer_pops_first_even_past_upto():
    """A correction never waits behind a drain already in progress."""
    q = SessionQueue()
    q.put("message", "a")
    upto = q.begin_drain()
    s = q.put("steer", "fix")
    assert q.pop_next(upto).id == s.id


def test_a_failed_item_does_not_lose_the_rest():
    """A popped item is the running one; the rest are still queued, so a failure
    stops the drain without dropping the lines behind it."""
    q = SessionQueue()
    boom = q.put("message", "boom")
    behind = q.put("message", "behind")
    upto = q.begin_drain()
    assert q.pop_next(upto).id == boom.id
    assert [i.id for i in q.items()] == [behind.id]
    assert q.pop_next(q.begin_drain()).id == behind.id


def test_begin_drain_is_the_newest_id_or_zero():
    q = SessionQueue()
    assert q.begin_drain() == 0
    q.put("message", "a")
    newest = q.put("wake", HumanMessage("w"))
    assert q.begin_drain() == newest.id


# --------------------------------------------------------------------------- #
# The message cap applies to typed lines only
# --------------------------------------------------------------------------- #
def test_cap_applies_to_messages_only():
    q = SessionQueue(max_messages=1)
    assert q.put("message", "a")
    assert q.put("message", "b") is None and q.put("steer", "s") and q.put("wake", HumanMessage("w"))


def test_the_cap_is_settable_after_construction():
    """The TUI builds the queue before it has a profile, so the cap arrives later."""
    q = SessionQueue()
    assert q.put("message", "a")
    q.max_messages = 1
    assert q.put("message", "b") is None
    q.max_messages = 2
    assert q.put("message", "b")


# --------------------------------------------------------------------------- #
# Per-turn handles: take, drop, close, settle
# --------------------------------------------------------------------------- #
def test_take_returns_records_with_a_token():
    q = SessionQueue()
    item = q.put("steer", "fix the test")
    handle = q.begin_turn()
    taken = handle.take()
    assert len(taken) == 1
    steer = taken[0]
    assert (steer.id, steer.text, steer.source) == (item.id, "fix the test", "user")
    assert steer.token == item.token and len(steer.token) == 32
    assert int(steer.token, 16) >= 0  # a uuid4 hex


def test_other_kinds_carry_no_token():
    q = SessionQueue()
    assert q.put("message", "a").token == ""
    assert q.put("reinvoke", HumanMessage("r")).token == ""
    assert q.put("wake", HumanMessage("w")).token == ""


def test_settle_restores_undelivered_at_front():
    q = SessionQueue()
    a = q.put("steer", "a")
    b = q.put("steer", "b")
    t = q.begin_turn()
    taken = t.take()
    assert [s.id for s in taken] == [a.id, b.id]
    q.settle(t, {taken[0].token})
    assert [i.id for i in q.items()] == [b.id] and not q.items()[0].in_flight


def test_a_restored_steer_keeps_its_id_and_order():
    q = SessionQueue()
    a = q.put("steer", "a")
    b = q.put("steer", "b")
    t = q.begin_turn()
    t.take()
    q.settle(t, set())
    assert [(i.id, i.order) for i in q.items()] == [(a.id, a.order), (b.id, b.order)]
    assert [s.id for s in q.begin_turn().take()] == [a.id, b.id]


def test_take_skips_in_flight_and_drop_removes():
    q = SessionQueue()
    a = q.put("steer", "a")
    t = q.begin_turn()
    t.take()
    assert t.take() == []
    t.drop(a.id)
    q.settle(t, set())
    assert len(q) == 0


def test_drop_only_removes_a_steer_of_its_own_handle():
    q = SessionQueue()
    a = q.put("steer", "a")
    first = q.begin_turn()
    first.take()
    q.close_turn(first)
    second = q.begin_turn()
    second.drop(a.id)  # not this handle's: a no-op
    q.settle(second, set())
    assert [i.id for i in q.items()] == [a.id] and q.items()[0].in_flight
    q.settle(first, set())  # its owner's settle puts it back to waiting
    assert not q.items()[0].in_flight


def test_closed_handle_take_returns_nothing():
    q = SessionQueue()
    t = q.begin_turn()
    q.settle(t, set())
    q.put("steer", "late")
    assert t.take() == [] and q.items()[0].kind == "steer" and not q.items()[0].in_flight


def test_close_turn_stops_takes():
    q = SessionQueue()
    q.put("steer", "a")
    t = q.begin_turn()
    q.close_turn(t)
    assert t.take() == []


def test_a_settled_handle_reports_nothing_and_leaves_waiting_steers():
    q = SessionQueue()
    a = q.put("steer", "a")
    t = q.begin_turn()
    t.take()
    q.settle(t, {a.token})
    assert t.take() == [] and len(q) == 0


def test_turn_steers_satisfy_the_steer_source_protocol():
    """The graph reads steers through ``SteerSource``; a turn handle must be one."""
    q = SessionQueue()
    handle: SteerSource = q.begin_turn()  # mypy: a structural check
    assert isinstance(handle, TurnSteers)
    assert handle.take() == []
    handle.drop(1)  # no such steer: a no-op, never a raise


# --------------------------------------------------------------------------- #
# Callbacks: after the lock, and never from take/drop
# --------------------------------------------------------------------------- #
def test_take_fires_no_callback():
    q = SessionQueue()
    q.put("steer", "a")
    calls: list[int] = []
    q.on_change(lambda: calls.append(1))
    t = q.begin_turn()
    t.take()
    t.drop(1)
    assert calls == []


def test_a_callback_can_call_back_into_the_queue():
    """The callback runs after the lock is released (the TUI subscribes a redraw
    that reads the queue). A callback under the lock would deadlock here."""
    q = SessionQueue()
    seen: list[int] = []
    q.on_change(lambda: seen.append(len(q)))
    done = threading.Event()

    def put() -> None:
        q.put("message", "a")
        done.set()

    threading.Thread(target=put, daemon=True).start()
    assert done.wait(5.0), "put deadlocked: the callback ran under the lock"
    assert seen == [1]


def test_the_firing_methods_and_the_unsubscribe():
    q = SessionQueue()
    calls: list[int] = []
    unsubscribe = q.on_change(lambda: calls.append(1))
    m = q.put("message", "a")
    q.edit(m.id, "b")
    q.up(m.id)
    q.drop_item(m.id)
    assert calls == [1, 1, 1, 1]
    assert q.put("message", "c")
    unsubscribe()
    calls.clear()
    assert q.clear({"message"}) == 0 and calls == []


def test_a_refused_put_fires_no_callback():
    q = SessionQueue(max_messages=1)
    q.put("message", "a")
    calls: list[int] = []
    q.on_change(lambda: calls.append(1))
    assert q.put("message", "b") is None and calls == []


# --------------------------------------------------------------------------- #
# has_ready / clear / items / count
# --------------------------------------------------------------------------- #
def test_has_ready():
    q = SessionQueue()
    assert q.has_ready() is False
    q.put("message", "a")
    assert q.has_ready() is True and q.has_ready(hold_messages=True) is False
    q.put("wake", HumanMessage("w"))
    assert q.has_ready(hold_messages=True) is True
    only_in_flight = SessionQueue()
    only_in_flight.put("steer", "s")
    only_in_flight.begin_turn().take()
    assert only_in_flight.has_ready() is False
    assert only_in_flight.pop_next(only_in_flight.begin_drain()) is None


def test_hold_exempt_skips_hold():
    """``hold_messages`` holds a line typed mid-turn, never one typed while idle."""
    q = SessionQueue()
    q.put("wake", HumanMessage("w"))
    held = q.put("message", "typed mid-turn")
    idle = q.put("message", "typed while idle", hold_exempt=True)
    assert held is not None and idle is not None
    assert held.hold_exempt is False  # the default
    assert idle.hold_exempt is True
    assert q.has_ready() is True
    assert q.has_ready(hold_messages=True) is True
    # The exempt line runs; the held one stays, behind the class order's wake.
    assert q.pop_next(q.begin_drain(), hold_messages=True) is idle
    assert q.pop_next(q.begin_drain(), hold_messages=True).kind == "wake"  # type: ignore[union-attr]
    assert q.pop_next(q.begin_drain(), hold_messages=True) is None
    assert [item.payload for item in q.items()] == ["typed mid-turn"]
    # Without the hold it is the ordinary first item again.
    assert q.pop_next(q.begin_drain()).payload == "typed mid-turn"  # type: ignore[union-attr]


def test_has_held_messages():
    """Only a waiting, non-exempt ``message`` counts: an idle line queues behind it."""
    q = SessionQueue()
    assert q.has_held_messages() is False
    q.put("steer", "s")
    q.put("wake", HumanMessage("w"))
    q.put("message", "typed while idle", hold_exempt=True)
    assert q.has_held_messages() is False
    held = q.put("message", "typed mid-turn")
    assert held is not None
    assert q.has_held_messages() is True
    assert q.drop_item(held.id) is True
    assert q.has_held_messages() is False


def test_clear_by_kind_counts_steers():
    q = SessionQueue()
    q.put("steer", "s")
    q.put("reinvoke", HumanMessage("r"))
    q.put("wake", HumanMessage("w"))
    m = q.put("message", "keep")
    assert q.clear({"steer", "reinvoke", "wake"}) == 1
    assert [i.id for i in q.items()] == [m.id]
    assert q.count("message") == 1


def test_clear_takes_an_in_flight_steer_and_settle_never_restores_it():
    q = SessionQueue()
    q.put("steer", "x")
    handle = q.begin_turn()
    handle.take()
    assert q.clear({"steer"}) == 1 and len(q) == 0
    q.settle(handle, set())
    assert len(q) == 0


def test_items_follow_pop_order_and_include_in_flight_steers():
    q = SessionQueue()
    w = q.put("wake", HumanMessage("w"))
    m = q.put("message", "a")
    s = q.put("steer", "s")
    q.begin_turn().take()
    assert [i.id for i in q.items()] == [s.id, m.id, w.id]
    assert CLASS_ORDER == ("steer", "message", "reinvoke", "wake")


def test_count_and_len():
    q = SessionQueue()
    assert len(q) == 0 and q.count() == 0
    q.put("steer", "s")
    q.put("message", "a")
    q.put("message", "b")
    assert len(q) == 3 and q.count() == 3
    assert q.count("message") == 2 and q.count("wake") == 0


# --------------------------------------------------------------------------- #
# edit / up / drop_item
# --------------------------------------------------------------------------- #
def test_edit_drop_up():
    q = SessionQueue()
    a = q.put("message", "a")
    b = q.put("message", "b")
    assert q.edit(b.id, "b2") and q.items()[1].payload == "b2"
    assert q.up(b.id)
    assert [i.id for i in q.items()] == [b.id, a.id]
    assert q.drop_item(a.id) and [i.id for i in q.items()] == [b.id]
    assert not q.drop_item(a.id)

    s = q.put("steer", "s")
    q.begin_turn().take()  # in flight
    assert not q.edit(s.id, "nope") and not q.up(s.id)


def test_edit_up_refuse_a_wake_and_up_keeps_the_class():
    q = SessionQueue()
    w = q.put("wake", HumanMessage("w"))
    m1 = q.put("message", "a")
    m2 = q.put("message", "b")
    assert not q.edit(w.id, "x") and not q.up(w.id)
    assert q.up(m2.id)
    assert [i.id for i in q.items()] == [m2.id, m1.id, w.id]


def test_drop_item_removes_a_wake():
    q = SessionQueue()
    w = q.put("wake", HumanMessage("w"))
    assert q.drop_item(w.id) and len(q) == 0


# --------------------------------------------------------------------------- #
# Carried from the Task 1 review
# --------------------------------------------------------------------------- #
def test_drop_item_refuses_an_in_flight_steer():
    """A steer the running turn has taken belongs to that turn: /queue cannot
    drop it (like edit/up), so the turn's correction is never silently lost.
    Once the turn settles it back to waiting, the drop works."""
    q = SessionQueue()
    s = q.put("steer", "s")
    handle = q.begin_turn()
    handle.take()  # in flight
    assert q.drop_item(s.id) is False
    assert [(i.id, i.in_flight) for i in q.items()] == [(s.id, True)]
    q.settle(handle, set())  # undelivered: back to waiting
    assert q.drop_item(s.id) is True and len(q) == 0


def test_a_steer_payload_must_be_text():
    """A steer is the user's plain text: a HumanMessage here would have been sent
    to the model as its repr, so put() refuses the payload outright."""
    q = SessionQueue()
    with pytest.raises(TypeError):
        q.put("steer", HumanMessage("fix it"))
    assert q.items() == [] and len(q) == 0
    # The other kinds still take a prepared HumanMessage (a wake or a re-invoke).
    assert q.put("wake", HumanMessage("w")) is not None


# --------------------------------------------------------------------------- #
# Thread safety
# --------------------------------------------------------------------------- #
def test_concurrent_put_and_take():
    """Four producers put 500 steers each while one turn loop takes and settles
    them: every token is delivered exactly once and nothing is left behind."""
    q = SessionQueue()
    producers, per_thread = 4, 500
    barrier = threading.Barrier(producers + 1)
    delivered: list[str] = []

    def produce() -> None:
        barrier.wait()
        for n in range(per_thread):
            q.put("steer", f"p{n}")

    threads = [threading.Thread(target=produce) for _ in range(producers)]
    for thread in threads:
        thread.start()
    barrier.wait()
    # Liveness FIRST: once every producer is done the queue is final, so the
    # count read after it cannot miss a put that lands in between.
    while any(t.is_alive() for t in threads) or q.count("steer"):
        handle = q.begin_turn()
        taken = handle.take()
        q.settle(handle, {s.token for s in taken})
        delivered.extend(s.token for s in taken)
    for thread in threads:
        thread.join()
    assert len(delivered) == producers * per_thread
    assert len(set(delivered)) == producers * per_thread
    assert len(q) == 0


# --------------------------------------------------------------------------- #
# The TUI imports the queue at boot: it must not pull the graph state module
# --------------------------------------------------------------------------- #
def test_the_queue_import_pulls_no_graph_state():
    """``ziro.graph.steer`` holds the record and the protocol only. Importing the
    queue (which the TUI does at boot) must not drag in ``ziro.graph.state`` and
    its graph stack. Run in a fresh subprocess so this session's imports cannot
    mask a regression."""
    code = (
        "import sys, ziro.queue.session, ziro.graph.steer; "
        "assert 'ziro.graph.state' not in sys.modules, 'the queue import pulled ziro.graph.state'; "
        "assert isinstance(ziro.graph.steer.Steer(1, 't', 'x'), ziro.graph.steer.Steer)"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr[-800:]


def test_a_steer_is_frozen_and_defaults_to_the_user():
    steer = Steer(id=1, token="abc", text="fix")
    assert steer.source == "user" and steer.text == "fix"
    try:
        steer.text = "no"  # type: ignore[misc]
    except Exception as exc:  # noqa: BLE001 - a frozen record is the assertion
        assert exc.__class__.__name__ == "FrozenInstanceError"
    else:  # pragma: no cover - unreachable while the record stays frozen
        raise AssertionError("Steer must be frozen")
