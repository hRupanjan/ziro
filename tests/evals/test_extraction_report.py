import extraction_report as er


def test_summarize_extra_cost_share_and_drafts():
    s = er.summarize(
        [{"cost": 0.04}, {"cost": 0.06}],
        [{"cost": 0.005, "input": 400, "output": 10, "drafts": ["a | b"]}, {"cost": 0.005, "input": 300, "output": 5, "drafts": []}],
    )
    assert round(s["extra_pct"], 6) == 10.0 and s["extractions"] == 2 and s["extraction_tokens"] == 715
    assert s["drafts"] == ["a | b"]
    assert er.summarize([], [])["extra_pct"] == 0.0


def test_parse_drafts_handles_fences_empty_and_garbage():
    body = '[{"title": "CI", "description": "d", "body": "Buildkite"}]'
    assert er.parse_drafts({"content": body}) == ["CI | Buildkite"]
    assert er.parse_drafts({"content": "```json\n" + body + "\n```"}) == ["CI | Buildkite"]
    assert er.parse_drafts({"content": "[]"}) == []
    assert er.parse_drafts({"content": "not json"}) == [] and er.parse_drafts(None) == []


def test_recall_counts_the_last_turn_of_each_conversation(tmp_path):
    import json

    f = tmp_path / "s.json"
    f.write_text(json.dumps({"results": [
        {"golden": "a", "turn": 0, "verdict": "pass"}, {"golden": "a", "turn": 1, "verdict": "fail"},
        {"golden": "b", "turn": 0, "verdict": "fail"}, {"golden": "b", "turn": 1, "verdict": "pass"},
    ]}))
    assert er.recall(str(f)) == (1, 2)
