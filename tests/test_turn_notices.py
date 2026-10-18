from ziro.io.turn_stream import TurnStream
from ziro.runtime.runner import TurnResult


def test_turn_stream_emits_each_notice_once():
    ts = TurnStream()
    ev1 = ts.on_state({"messages": [], "turn_notices": ["attached: a.py"]})
    ev2 = ts.on_state({"messages": [], "turn_notices": ["attached: a.py", "model rejected media; sent as text"]})
    assert [e.text for e in ev1 if e.kind == "notice"] == ["attached: a.py"]
    assert [e.text for e in ev2 if e.kind == "notice"] == ["model rejected media; sent as text"]


def test_turn_result_json_has_notices():
    r = TurnResult(thread_id="t", agent_id="a", reply="ok", notices=["attached: a.py"])
    assert r.to_json()["notices"] == ["attached: a.py"]
