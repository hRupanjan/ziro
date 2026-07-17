from pathlib import Path

from ziro.core.config import load_tool_policy


def test_load_tool_policy_defaults_budgets_to_none(tmp_path):
    # Missing file → both budgets default None.
    missing = tmp_path / "nope.yaml"
    pol = load_tool_policy(missing)
    assert pol["soft_tool_round_budget"] is None
    assert pol["hard_tool_round_budget"] is None


def test_load_tool_policy_reads_budgets(tmp_path):
    p = tmp_path / "tool_policy.yaml"
    p.write_text("soft_tool_round_budget: 40\nhard_tool_round_budget: 60\n")
    pol = load_tool_policy(p)
    assert pol["soft_tool_round_budget"] == 40
    assert pol["hard_tool_round_budget"] == 60
