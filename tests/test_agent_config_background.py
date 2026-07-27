"""Shipped agent profiles use the collapsed background config (spec 2026-07-27)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

AGENTS = Path("packages/ziro-core/src/ziro/agents")
# Discovered from disk (not hardcoded) so a future agent directory is picked up
# automatically instead of silently sitting outside the test's coverage.
# Path.glob("*/...") already skips dot-prefixed dirs like .subagents/.
SHELL_AGENTS = sorted(p.parent.name for p in AGENTS.glob("*/shell_policy.yaml"))
SUBAGENT_AGENTS = sorted(p.parent.name for p in AGENTS.glob("*/subagent_policy.yaml"))
DEAD_TOOLS = {
    "shell:run_shell_bg", "shell:read_shell_bg", "shell:kill_shell_bg",
}

# Floor: today's known agents must still be found. If one vanishes from disk,
# this fails loudly instead of the parametrized tests quietly shrinking.
KNOWN_SHELL_AGENTS = {"default", "coder", "analyst", "researcher"}
KNOWN_SUBAGENT_AGENTS = {
    "default", "coder", "analyst", "researcher",
    "architect", "product_manager", "writer",
}


def test_shell_agents_discovery_covers_known_agents():
    assert KNOWN_SHELL_AGENTS <= set(SHELL_AGENTS)


def test_subagent_agents_discovery_covers_known_agents():
    assert KNOWN_SUBAGENT_AGENTS <= set(SUBAGENT_AGENTS)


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
