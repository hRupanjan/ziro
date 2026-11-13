from langchain_core.messages import AIMessage, HumanMessage

from ziro.graph import time_budget


def test_no_budget_adds_nothing(monkeypatch):
    monkeypatch.delenv("ZIRO_TIME_BUDGET", raising=False)
    assert time_budget.time_left_note() is None


def test_bad_budget_is_ignored(monkeypatch):
    monkeypatch.setenv("ZIRO_TIME_BUDGET", "50m")
    assert time_budget.time_left_note() is None


def test_time_left_counts_down_then_says_finish(monkeypatch):
    monkeypatch.setenv("ZIRO_TIME_BUDGET", "3000")
    start = time_budget._START
    assert time_budget.time_left_note(start + 600) == "[Time left: 40 of 50 min.]"
    late = time_budget.time_left_note(start + 2500)
    assert late is not None and late.startswith("[Time left: 8 of 50 min. Finish now")
    assert time_budget.time_left_note(start + 9999).startswith("[Time left: 0 of 50 min.")


def _sent(monkeypatch, tmp_path, budget):
    monkeypatch.chdir(tmp_path)
    import ziro.graph.nodes as nodes_mod
    from tests.test_nodes import _make_config, _make_node

    if budget:
        monkeypatch.setenv("ZIRO_TIME_BUDGET", budget)
    else:
        monkeypatch.delenv("ZIRO_TIME_BUDGET", raising=False)
    node, fake_llm = _make_node(nodes_mod, tmp_path)
    fake_llm.invoke.return_value = AIMessage(content="ok")
    out = node({"messages": [HumanMessage(content="hi")], "active_tools": []}, _make_config())
    return fake_llm.invoke.call_args[0][0], out


def test_node_sends_the_note_last_and_does_not_keep_it(monkeypatch, tmp_path):
    sent, out = _sent(monkeypatch, tmp_path, "3000")
    assert sent[-1].content.startswith("[Time left:")
    assert all("Time left" not in str(m.content) for m in out["messages"])


def test_node_request_is_unchanged_without_a_budget(monkeypatch, tmp_path):
    sent, _ = _sent(monkeypatch, tmp_path, None)
    assert sent[-1].content == "hi"


def test_child_window_is_the_parents_wait_capped_by_the_run(monkeypatch):
    monkeypatch.delenv("ZIRO_TIME_BUDGET", raising=False)
    assert time_budget.child_window(300) is None  # chat: no clock for children either
    monkeypatch.setenv("ZIRO_TIME_BUDGET", "3000")
    start = time_budget._START
    assert time_budget.child_window(300, now=start + 600) == (start + 600, 300)
    assert time_budget.child_window(300, now=start + 2900) == (start + 2900, 100)  # run nearly over
    assert time_budget.child_window(300, now=start + 9999)[1] == 0


def test_child_note_counts_its_own_window(monkeypatch):
    monkeypatch.setenv("ZIRO_TIME_BUDGET", "3000")
    window = (100.0, 300.0)
    assert time_budget.time_left_note(now=160.0, window=window) == "[Time left: 4 of 5 min.]"
    late = time_budget.time_left_note(now=370.0, window=window)
    assert late == "[Time left: 0 of 5 min. Finish now: stop exploring and send your answer with what you have.]"


def test_node_uses_the_childs_window(monkeypatch, tmp_path):
    import time

    monkeypatch.chdir(tmp_path)
    import ziro.graph.nodes as nodes_mod
    from tests.test_nodes import _make_config, _make_node

    monkeypatch.setenv("ZIRO_TIME_BUDGET", "3000")
    node, fake_llm = _make_node(nodes_mod, tmp_path)
    fake_llm.invoke.return_value = AIMessage(content="ok")
    config = _make_config()
    config["configurable"]["time_window"] = (time.monotonic(), 300.0)
    node({"messages": [HumanMessage(content="hi")], "active_tools": []}, config)
    assert fake_llm.invoke.call_args[0][0][-1].content.endswith("of 5 min.]")
