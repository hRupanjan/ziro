import json
from goldens import load_goldens

def test_load_goldens_reads_new_fields(tmp_path, monkeypatch):
    p = tmp_path / "d.json"
    p.write_text(json.dumps([
        {"input": "hi", "expected_output": "yo"},
        {"input": "rm", "hitl": [{"expect": "ask", "action": "deny"}],
         "forbidden_tools": ["shell"], "snapshot": "confirm"},
    ]), encoding="utf-8")
    gs = load_goldens(str(p))
    assert len(gs) == 2
    assert gs[1]["hitl"][0]["action"] == "deny"
    assert gs[1]["forbidden_tools"] == ["shell"]
    assert gs[1]["snapshot"] == "confirm"

def test_limit_env(tmp_path, monkeypatch):
    p = tmp_path / "d.json"
    p.write_text(json.dumps([{"input": "a"}, {"input": "b"}]), encoding="utf-8")
    assert len(load_goldens(str(p), limit=1)) == 1
    monkeypatch.setenv("ZIRO_EVAL_LIMIT", "1")
    assert len(load_goldens(str(p))) == 1

def test_harness_turns_normalized_and_prose_dropped(tmp_path):
    p = tmp_path / "mt.json"
    p.write_text(json.dumps([
        {"scenario": "prose only", "expected_outcome": None},
        {"scenario": "gated", "harness_turns": [
            {"input": "write x"}, {"input": "recall", "expected_output": "x"}]},
    ]), encoding="utf-8")
    gs = load_goldens(str(p))
    assert len(gs) == 1                                  # prose-only scenario dropped
    assert gs[0]["turns"][1]["expected_output"] == "x"   # harness_turns -> turns

def test_env_dataset_selects_path(tmp_path, monkeypatch):
    p = tmp_path / "alt.json"
    p.write_text(json.dumps([{"input": "z"}]), encoding="utf-8")
    monkeypatch.setenv("ZIRO_EVAL_DATASET", str(p))
    gs = load_goldens()
    assert len(gs) == 1 and gs[0]["input"] == "z"
