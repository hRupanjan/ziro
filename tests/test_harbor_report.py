"""evals/harbor/report.py: delegation and token counts from a trial's messages."""

import importlib.util
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

_PATH = Path(__file__).resolve().parents[1] / "evals" / "harbor" / "report.py"
_spec = importlib.util.spec_from_file_location("harbor_report", _PATH)
assert _spec and _spec.loader
report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(report)


def _ai(*names: str, tokens: int = 10) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": n, "args": {}, "id": f"c{i}"} for i, n in enumerate(names)],
                     usage_metadata={"input_tokens": tokens, "output_tokens": 0, "total_tokens": tokens})


def test_counts_both_spawn_tools_and_sums_tokens():
    msgs = [HumanMessage("fix it"), _ai("grep", "spawn_subagent", tokens=5),
            ToolMessage("ok", tool_call_id="c1"), _ai("dispatch_subagents", "run_shell", tokens=7)]
    assert report.message_stats(msgs) == (12, 2)


def test_a_trial_that_never_delegated_is_visible_in_the_summary():
    rows = [{"task": "t", "reward": 1.0, "exit": "0", "error": None, "tokens": 1, "spawns": 0},
            {"task": "t", "reward": 0.0, "exit": "3", "error": None, "tokens": 3, "spawns": 2}]
    s = report.summarize(rows)
    assert (s["delegated_trials"], s["step_limit"], s["pass@k"], s["pass^k"]) == (1, 1, 1.0, 0.0)


def test_child_runs_come_from_spawn_record(tmp_path):
    import sqlite3

    db = tmp_path / "checkpoints.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE spawn_record (depth INTEGER, status TEXT, result TEXT)")
    con.executemany("INSERT INTO spawn_record VALUES (?, ?, ?)", [
        (0, "done", None),
        (1, "error", '{"status": "recursion", "tokens": 900}'),
        (1, "done", '{"status": "completed"}'),  # a build that did not record tokens
    ])
    con.commit()
    con.close()
    # the depth-0 root turn is not a child
    assert sorted(report.child_runs(db), key=str) == [("done", None), ("error", 900)]
    assert report.child_runs(tmp_path / "missing.db") == []


def test_turns_cached_tokens_and_scripts_are_counted():
    cached = _ai("run_code", tokens=9)
    assert cached.usage_metadata is not None
    cached.usage_metadata["input_token_details"] = {"cache_read": 4}
    msgs = [HumanMessage("fix it"), cached, ToolMessage("ok", tool_call_id="c0"), _ai("grep"), AIMessage(content="no usage")]
    assert report.turn_stats(msgs) == (2, 4, 1)


def test_an_arm_that_never_ran_a_script_is_visible_in_the_summary():
    row = {"task": "t", "reward": 1.0, "exit": "0", "error": None, "tokens": 1, "spawns": 0}
    s = report.summarize([{**row, "scripts": 0, "model_turns": 4, "agent_s": None},
                          {**row, "scripts": 2, "model_turns": 2, "agent_s": 30.0}])
    assert (s["scripted_trials"], s["mean_model_turns"], s["mean_agent_s"]) == (1, 3.0, 30.0)
