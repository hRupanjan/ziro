from cascade import Trajectory, score_case

def _raise(*a):  # judge that must never be called on deterministic FAIL
    raise AssertionError("judge called")

def test_wrong_tools_fails_without_judge():
    g = {"input": "x", "expected_tools": ["search_rag"], "expected_output": "y"}
    t = Trajectory(tool_names=["write_file"], final_reply="done")
    r = score_case(g, t, _raise)
    assert r.verdict == "fail" and r.judged is False
    assert "tool" in r.reason.lower()

def test_forbidden_tool_fails_without_judge():
    g = {"input": "x", "forbidden_tools": ["shell"]}
    t = Trajectory(tool_names=["shell"], final_reply="ok")
    r = score_case(g, t, _raise)
    assert r.verdict == "fail" and r.judged is False

def test_step_cap_fails_without_judge():
    g = {"input": "x"}
    t = Trajectory(tool_names=["a"] * 20, final_reply="ok")
    r = score_case(g, t, _raise, step_cap=18)
    assert r.verdict == "fail" and r.judged is False

def test_empty_reply_fails_without_judge():
    g = {"input": "x", "expected_output": "y"}
    t = Trajectory(tool_names=[], final_reply="   ")
    r = score_case(g, t, _raise)
    assert r.verdict == "fail" and r.judged is False

def test_no_expected_output_passes_deterministically():
    g = {"input": "x", "expected_tools": ["search_rag"]}
    t = Trajectory(tool_names=["search_rag"], final_reply="here")
    r = score_case(g, t, _raise)
    assert r.verdict == "pass" and r.judged is False

def test_residual_goes_to_judge():
    g = {"input": "x", "expected_output": "the answer"}
    t = Trajectory(tool_names=[], final_reply="the answer, roughly")
    calls = []
    def judge(i, a, e):
        calls.append((i, a, e)); return (True, 0.9, "close enough")
    r = score_case(g, t, judge)
    assert r.judged is True and r.verdict == "pass" and r.score == 0.9
    assert calls == [("x", "the answer, roughly", "the answer")]


def test_dict_shaped_expected_tools_match():
    # real dataset shape: expected_tools as list of dicts with "name" key
    g = {"input": "x", "expected_tools": [{"name": "write_file"}]}
    t = Trajectory(tool_names=["write_file"], final_reply="done")
    r = score_case(g, t, _raise)
    # must not raise and must NOT be a tool-mismatch fail
    assert r.verdict != "fail" or "tool" not in r.reason.lower()


def test_dict_shaped_expected_tools_mismatch():
    g = {"input": "x", "expected_tools": [{"name": "write_file"}], "expected_output": "y"}
    t = Trajectory(tool_names=["read_file"], final_reply="done")
    r = score_case(g, t, _raise)
    assert r.verdict == "fail"
    assert "tool" in r.reason.lower()


def test_confident_jev_skips_judge():
    g = {"input": "x", "expected_output": "the answer"}
    t = Trajectory(tool_names=[], final_reply="the answer")
    def jev(i, a, e):  # high confidence -> its verdict stands, judge untouched
        return (True, 0.95, 0.9, "p=0.95")
    r = score_case(g, t, _raise, jev=jev, jev_confidence=0.6)
    assert r.judged is False and r.verdict == "pass" and r.score == 0.95
    assert r.reason.startswith("jev:")


def test_confident_jev_can_fail_without_judge():
    g = {"input": "x", "expected_output": "the answer"}
    t = Trajectory(tool_names=[], final_reply="nope")
    def jev(i, a, e):
        return (False, 0.05, 0.9, "p=0.05")
    r = score_case(g, t, _raise, jev=jev, jev_confidence=0.6)
    assert r.judged is False and r.verdict == "fail"


def test_low_confidence_jev_escalates_to_judge():
    g = {"input": "x", "expected_output": "the answer"}
    t = Trajectory(tool_names=[], final_reply="maybe the answer")
    def jev(i, a, e):  # hedging -> fall through
        return (True, 0.55, 0.1, "p=0.55")
    calls = []
    def judge(i, a, e):
        calls.append((i, a, e)); return (True, 0.9, "close enough")
    r = score_case(g, t, judge, jev=jev, jev_confidence=0.6)
    assert r.judged is True and r.verdict == "pass" and r.score == 0.9
    assert calls == [("x", "maybe the answer", "the answer")]
