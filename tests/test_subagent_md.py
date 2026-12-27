"""Tests for single-file subagent definitions (``.subagents/*.agent.md``).

Covers the offline-safe contract: frontmatter/body parsing, namespace/wildcard tool
expansion, the md-driven ``AgentProfile`` (persona + tool policy + skill scope), and
the picker/spawn separation. The live skill-scoping behaviour (search_skills filtered
by ``scoped_skills``) is exercised end-to-end elsewhere; here we pin the wiring.
"""

from __future__ import annotations

from pathlib import Path

from langchain_core.tools import tool


# ---------------------------------------------------------------------------
# parse_agent_md
# ---------------------------------------------------------------------------

def _write(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_parse_agent_md_splits_frontmatter_and_body(tmp_path):
    from ziro.core.agent_md import parse_agent_md

    md = _write(
        tmp_path, "scout.agent.md",
        "---\nname: Scout\nskills:\n  - deep-research\n---\nYou are Scout.\nLine two.\n",
    )
    fm, body = parse_agent_md(md)
    assert fm["name"] == "Scout"
    assert fm["skills"] == ["deep-research"]
    assert body == "You are Scout.\nLine two."


def test_parse_agent_md_no_frontmatter_is_all_body(tmp_path):
    from ziro.core.agent_md import parse_agent_md

    md = _write(tmp_path, "x.agent.md", "Just a persona, no fences.")
    fm, body = parse_agent_md(md)
    assert fm == {}
    assert body == "Just a persona, no fences."


def test_parse_agent_md_malformed_frontmatter_degrades(tmp_path):
    from ziro.core.agent_md import parse_agent_md

    md = _write(tmp_path, "x.agent.md", "---\n: : not: valid: yaml:\n---\nbody")
    fm, body = parse_agent_md(md)
    assert fm == {}  # never raises; empties out
    assert body == "body"


def test_subagent_id_from_path():
    from ziro.core.agent_md import subagent_id_from_path

    assert subagent_id_from_path(Path("/a/b/scout.agent.md")) == "scout"


# ---------------------------------------------------------------------------
# ToolRegistry.expand
# ---------------------------------------------------------------------------

def _reg_with(*qnames):
    from ziro.tools.registry import ToolRegistry

    reg = ToolRegistry()
    for q in qnames:
        ns, name = q.split(":", 1)

        @tool
        def _t() -> str:
            """noop"""
            return ""

        _t.name = name
        reg.register(_t, ns)
    return reg


def test_expand_bare_namespace_and_wildcard():
    reg = _reg_with("rag:search_rag", "rag:search_skills", "memory:save_memory")
    assert set(reg.expand(["rag"])) == {"rag:search_rag", "rag:search_skills"}
    assert set(reg.expand(["rag:*"])) == {"rag:search_rag", "rag:search_skills"}
    assert set(reg.expand(["rag", "memory"])) == {
        "rag:search_rag", "rag:search_skills", "memory:save_memory",
    }


def test_expand_passes_through_concrete_and_dedupes():
    reg = _reg_with("rag:search_rag", "rag:search_skills")
    # concrete + the namespace that already includes it → no duplicates
    out = reg.expand(["rag:search_rag", "rag"])
    assert out.count("rag:search_rag") == 1
    assert set(out) == {"rag:search_rag", "rag:search_skills"}


def test_expand_view_only_yields_visible_tools():
    reg = _reg_with("rag:search_rag", "rag:search_skills", "memory:save_memory")
    view = reg.view({"rag:search_rag", "memory:save_memory"})
    # 'rag' in the restricted view expands to only the rag tool it exposes
    assert view.expand(["rag"]) == ["rag:search_rag"]


# ---------------------------------------------------------------------------
# md-driven AgentProfile
# ---------------------------------------------------------------------------

def test_load_subagent_md_profile(tmp_path):
    from ziro.core.agent_profiles import _load_subagent_md

    md = _write(
        tmp_path, "scout.agent.md",
        "---\nname: Scout\ndescription: d\nmodel: null\n"
        "tools:\n  - rag:search_skills\nnamespaces:\n  - memory\n"
        "skills:\n  - deep-research\nsoul: |\n  soul text\n---\nPersona body.\n",
    )
    p = _load_subagent_md(md)
    assert p.agent_id == "scout"
    assert p.name == "Scout"
    assert p.enabled is True
    assert p.skills == ["deep-research"]
    assert p.agent_md_path == md
    # persona
    cfg = p.load_agent_config()
    assert cfg.system_prompt == "Persona body."
    assert cfg.soul_prompt.strip() == "soul text"
    # tool policy = tools + namespaces (expanded later by the registry)
    assert p.load_tool_policy().core_tools == ["rag:search_skills", "memory"]


def test_disabled_subagent_excluded_from_list(tmp_path, monkeypatch):
    import ziro.core.agent_profiles as ap

    _write(tmp_path, "on.agent.md", "---\nname: On\nenabled: true\n---\nbody")
    _write(tmp_path, "off.agent.md", "---\nname: Off\nenabled: false\n---\nbody")
    monkeypatch.setattr(ap, "SUBAGENTS_DIR", tmp_path)

    assert {p.agent_id for p in ap.all_subagent_profiles()} == {"on", "off"}
    assert {p.agent_id for p in ap.list_subagent_profiles()} == {"on"}
    assert ap.get_subagent_profile("off").enabled is False


def test_add_subagent_scaffolds_valid_profile(tmp_path, monkeypatch):
    """`manage_agents add-subagent` writes a parseable, spawnable definition."""
    import argparse

    import ziro_cli.cli.manage_agents as ma
    from ziro.core.agent_profiles import _load_subagent_md

    monkeypatch.setattr(ma, "_subagents_root", lambda: tmp_path)
    args = argparse.Namespace(
        agent_id="probe", name="Probe", description="d", model=None,
        tools=None, namespaces="rag,memory", skills="deep-research",
    )
    assert ma.cmd_add_subagent(args) == 0

    md = tmp_path / "probe.agent.md"
    assert md.exists()
    p = _load_subagent_md(md)
    assert p.agent_id == "probe"
    assert p.name == "Probe"
    assert p.enabled is True
    assert p.skills == ["deep-research"]
    pol = p.load_tool_policy().core_tools
    assert "rag" in pol and "memory" in pol  # namespace tokens preserved
    assert p.load_agent_config().system_prompt.startswith("You are Probe")

    # idempotency guard: a second add refuses rather than clobbering.
    assert ma.cmd_add_subagent(args) == 1


def test_subagents_absent_from_top_level_picker(tmp_path, monkeypatch):
    """A subagent in .subagents/ is spawn-only — never a selectable top-level agent."""
    import ziro.core.agent_profiles as ap

    subdir = tmp_path / ".subagents"
    subdir.mkdir()
    _write(subdir, "scout.agent.md", "---\nname: Scout\n---\nbody")
    monkeypatch.setattr(ap, "AGENTS_DIR", tmp_path)
    monkeypatch.setattr(ap, "SUBAGENTS_DIR", subdir)

    top_ids = {p.agent_id for p in ap.all_agent_profiles()}
    assert "scout" not in top_ids  # dot-dir skipped by the agent-folder walk
    assert "scout" in {p.agent_id for p in ap.list_subagent_profiles()}


def test_parse_requires():
    from ziro.core.agent_md import parse_requires

    assert parse_requires({"requires": ["vision", "telepathy", "vision", "reasoning"]}) == (
        ("vision", "reasoning"),
        ["telepathy"],
    )
    assert parse_requires({}) == ((), [])


def test_subagent_profile_reads_requires(tmp_path):
    from ziro.core.agent_profiles import _load_subagent_md

    md = _write(
        tmp_path, "x.agent.md",
        "---\nname: X\ndescription: d\nrequires: [long_context, nope]\n---\nBody.\n",
    )
    assert _load_subagent_md(md).requires == ("long_context",)


def test_agent_md_response_format_frontmatter(tmp_path):
    from ziro.core.agent_profiles import _load_subagent_md

    md = _write(
        tmp_path, "x.agent.md",
        "---\nresponse_format:\n  type: object\n  properties:\n    n: {type: integer}\n---\nBody.\n",
    )
    assert _load_subagent_md(md).response_format == {
        "type": "object", "properties": {"n": {"type": "integer"}},
    }
    assert _load_subagent_md(_write(tmp_path, "y.agent.md", "---\nname: Y\n---\nBody.\n")).response_format is None
    bad = _write(tmp_path, "z.agent.md", "---\nresponse_format: [1, 2]\n---\nBody.\n")
    assert _load_subagent_md(bad).response_format is None
