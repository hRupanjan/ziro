"""evals/harbor/restrict_network.py: the agent phase of a task gets only the model API host."""

import sys
import tomllib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # repo root: evals/ is not installed

from evals.harbor import restrict_network as rn  # noqa: E402

SWEBENCH = """[metadata]
difficulty = "<15 min fix"

[verifier]
timeout_sec = 3000

[agent]
# agent budget
timeout_sec = 3000

[environment]
cpus = 1
"""


def test_agent_phase_is_allowlisted_and_everything_else_kept():
    out = tomllib.loads(rn.restrict(SWEBENCH, ["openrouter.ai"]))
    assert out["agent"] == {"network_mode": "allowlist", "allowed_hosts": ["openrouter.ai"], "timeout_sec": 3000}
    assert out["environment"] == {"cpus": 1} and out["verifier"] == {"timeout_sec": 3000}


def test_a_task_without_an_agent_table_gets_one():
    out = tomllib.loads(rn.restrict("[verifier]\ntimeout_sec = 10\n", ["api.anthropic.com"]))
    assert out["agent"]["allowed_hosts"] == ["api.anthropic.com"]


def test_a_policy_the_task_already_sets_is_never_replaced():
    text = SWEBENCH.replace("# agent budget", 'network_mode = "no-network"')
    with pytest.raises(ValueError):
        rn.restrict(text, ["openrouter.ai"])


def test_an_allowlist_this_script_wrote_is_repointed_and_nothing_else():
    first = rn.restrict(SWEBENCH, ["openrouter.ai"])
    out = tomllib.loads(rn.rehost(first, ["openrouter.ai", "cloud.langfuse.com"]))
    assert out["agent"]["allowed_hosts"] == ["openrouter.ai", "cloud.langfuse.com"]
    assert out["agent"]["timeout_sec"] == 3000 and out["environment"] == {"cpus": 1}
    authored = rn.restrict(SWEBENCH, ["example.com"])
    with pytest.raises(ValueError):
        rn.rehost(authored, ["openrouter.ai"])
