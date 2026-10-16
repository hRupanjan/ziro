"""tools loader: same values as the dict reader."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ziro.core import agent_profiles as ap

KEYS = ("core_tools", "search_k", "max_active", "denylist", "soft_tool_round_budget", "hard_tool_round_budget")
BUNDLED = sorted(p.parent.name for p in ap.AGENTS_DIR.glob("*/settings.yaml"))
SUBAGENTS = sorted(p.name.removesuffix(".agent.md") for p in ap.SUBAGENTS_DIR.glob("*.agent.md"))


def _get(policy: object, key: str) -> object:
    return policy.get(key) if isinstance(policy, dict) else getattr(policy, key)


@pytest.mark.parametrize("agent_id", BUNDLED)
def test_bundled_tool_policy_characterization(agent_id: str) -> None:
    profile = ap._load_profile_dir(ap.AGENTS_DIR / agent_id)
    raw = profile._section("tools") or {}
    expected = {
        "core_tools": raw.get("core_tools", []),
        "search_k": raw.get("search_k", 5),
        "max_active": raw.get("max_active", 20),
        "denylist": raw.get("denylist", []),
        "soft_tool_round_budget": raw.get("soft_tool_round_budget"),
        "hard_tool_round_budget": raw.get("hard_tool_round_budget"),
    }
    pol = profile.load_tool_policy()
    assert {k: _get(pol, k) for k in KEYS} == expected


@pytest.mark.parametrize("sub_id", SUBAGENTS)
def test_subagent_md_tool_policy_characterization(sub_id: str) -> None:
    from ziro.core.agent_md import parse_agent_md

    profile = ap.get_subagent_profile(sub_id)
    assert profile.agent_md_path is not None
    fm, _ = parse_agent_md(profile.agent_md_path)
    pol = profile.load_tool_policy()
    tools, namespaces, denylist, search_k = (fm.get(key) for key in ("tools", "namespaces", "denylist", "search_k"))
    assert _get(pol, "core_tools") == (tools if isinstance(tools, list) else []) + (namespaces if isinstance(namespaces, list) else [])
    assert _get(pol, "search_k") == (search_k if isinstance(search_k, int) else 5)
    assert _get(pol, "denylist") == (denylist if isinstance(denylist, list) else [])


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"core_tools": ["rag", "fs:*"], "search_k": 3, "max_active": 9, "denylist": ["a:b"]},
        {"soft_tool_round_budget": 10, "hard_tool_round_budget": 20, "unknown": 1},
        {"denylist": []},
    ],
)
def test_odd_but_valid_tool_policy(tmp_path: Path, raw: dict) -> None:
    from ziro.core.config import load_tool_policy

    f = tmp_path / "tool_policy.yaml"
    f.write_text(yaml.safe_dump(raw), encoding="utf-8")
    pol = load_tool_policy(f)
    defaults = {"core_tools": [], "search_k": 5, "max_active": 20, "denylist": [],
                "soft_tool_round_budget": None, "hard_tool_round_budget": None}
    assert {k: _get(pol, k) for k in KEYS} == {**defaults, **{k: v for k, v in raw.items() if k in KEYS}}


import logging  # noqa: E402

from ziro.core.agent_models import ToolPolicy  # noqa: E402


def test_returns_model(tmp_path: Path) -> None:
    from ziro.core.config import load_tool_policy

    assert load_tool_policy(tmp_path / "missing.yaml") == ToolPolicy()


def test_invalid_values_fall_back(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from ziro.core.config import load_tool_policy

    f = tmp_path / "tool_policy.yaml"
    f.write_text("core_tools:\nsearch_k: '7'\ndenylist: web:web_fetch\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        pol = load_tool_policy(f)
    assert (pol.core_tools, pol.search_k, pol.denylist) == ([], 7, ["web:web_fetch"])


def test_yaml_error_still_raises(tmp_path: Path) -> None:
    from ziro.core.config import load_tool_policy

    f = tmp_path / "tool_policy.yaml"
    f.write_text("core_tools: [unclosed\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        load_tool_policy(f)


def test_agent_md_bad_search_k_falls_back(tmp_path: Path) -> None:
    md = tmp_path / "probe.agent.md"
    md.write_text("---\nname: Probe\ntools: [rag:search_rag]\nsearch_k: lots\n---\nBody\n", encoding="utf-8")
    profile = ap._load_subagent_md(md)
    pol = profile.load_tool_policy()
    assert (pol.core_tools, pol.search_k) == (["rag:search_rag"], 5)


def test_resolve_child_allowed_takes_model() -> None:
    from ziro.subagents.orchestrator import resolve_child_allowed
    from ziro.tools.registry import ToolRegistry

    allowed = resolve_child_allowed(ToolRegistry(), ToolPolicy(core_tools=["a:b"]), {"a:b", "c:d"})
    assert allowed == {"a:b"}
