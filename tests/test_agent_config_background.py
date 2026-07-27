"""Shipped agent profiles use the collapsed background config (spec 2026-07-27)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

AGENTS = Path("packages/ziro-core/src/ziro/agents")
SHELL_AGENTS = ["default", "coder", "analyst", "researcher"]
SUBAGENT_AGENTS = [
    "default", "coder", "analyst", "researcher",
    "architect", "product_manager", "writer",
]
DEAD_TOOLS = {
    "shell:run_shell_bg", "shell:read_shell_bg", "shell:kill_shell_bg",
}


@pytest.mark.parametrize("agent", SHELL_AGENTS)
def test_shell_policy_has_background_keys(agent):
    cfg = yaml.safe_load((AGENTS / agent / "shell_policy.yaml").read_text())
    assert cfg["background"] in {"auto", "always", "never"}
    assert cfg["timeout_s"] == 120


@pytest.mark.parametrize("agent", SUBAGENT_AGENTS)
def test_subagent_policy_has_background_keys(agent):
    cfg = yaml.safe_load((AGENTS / agent / "subagent_policy.yaml").read_text())
    assert cfg["background"] in {"auto", "always", "never"}
    assert cfg["timeout_s"] == 300
    assert "enable_background" not in cfg
    assert cfg["max_parallel"] <= cfg["max_background"]


@pytest.mark.parametrize("agent", SHELL_AGENTS)
def test_permissions_have_no_dead_bg_entries(agent):
    cfg = yaml.safe_load((AGENTS / agent / "permissions.yaml").read_text())
    listed = set()
    for key in ("allow", "ask", "deny", "dangerous_default_deny"):
        listed.update(cfg.get(key) or [])
    assert not (listed & DEAD_TOOLS), f"{agent} still lists a deleted tool"


def test_default_agent_still_hitl_gates_shell():
    cfg = yaml.safe_load((AGENTS / "default" / "permissions.yaml").read_text())
    assert "shell:run_shell" in (cfg.get("ask") or [])
    allow = set(cfg.get("allow") or [])
    assert {"shell:run_shell", "shell:read_shell", "shell:kill_shell"} <= allow
