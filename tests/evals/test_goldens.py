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
