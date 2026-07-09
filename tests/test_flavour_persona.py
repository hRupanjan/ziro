"""Flavour shared persona — Phase A: folder restructure + discovery + persona field;
Phase B: injection into make_agent_node's soul composition + bundled personas.

See docs/superpowers/plans/2026-07-05-flavour-persona.md and
docs/superpowers/specs/2026-07-05-flavour-persona-design.md.
"""
from __future__ import annotations

import importlib


def test_manifest_has_empty_persona_by_default(tmp_path):
    from ziro.core.flavours import load_flavour

    d = tmp_path / "x"
    d.mkdir()
    (d / "flavour.yaml").write_text(
        "name: x\ndescription: d\ndefault_agent: default\nagents: [default]\n",
        encoding="utf-8",
    )
    m = load_flavour(d / "flavour.yaml")
    assert m.persona == ""


def test_manifest_loads_sibling_persona_md(tmp_path):
    from ziro.core.flavours import load_flavour

    d = tmp_path / "x"
    d.mkdir()
    (d / "flavour.yaml").write_text(
        "name: x\ndescription: d\ndefault_agent: default\nagents: [default]\n",
        encoding="utf-8",
    )
    (d / "persona.md").write_text("You are a terse robot.\n", encoding="utf-8")
    m = load_flavour(d / "flavour.yaml")
    assert m.persona == "You are a terse robot."


def test_bundled_flavours_resolve_from_folders(monkeypatch, tmp_path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    from ziro.core.agent_profiles import all_flavours

    assert {f.name for f in all_flavours()} >= {"chat", "research", "safe"}


def test_persona_with_invalid_utf8_bytes_degrades(tmp_path):
    """A hand-edited persona.md saved in a non-UTF-8 codepage (common on
    Windows) must NOT raise — the module's contract is "parsing degrades,
    never raises". read_text(encoding='utf-8') raises UnicodeDecodeError
    (a ValueError subclass, not OSError) on such bytes."""
    from ziro.core.flavours import load_flavour

    d = tmp_path / "x"
    d.mkdir()
    (d / "flavour.yaml").write_text(
        "name: x\ndescription: d\ndefault_agent: default\nagents: [default]\n",
        encoding="utf-8",
    )
    (d / "persona.md").write_bytes(b"\xff\xfe bad")
    m = load_flavour(d / "flavour.yaml")  # must not raise
    assert isinstance(m.persona, str)
    assert m.persona == ""
    # the manifest's other fields still loaded from flavour.yaml
    assert m.name == "x"
    assert m.default_agent == "default"


# --------------------------------------------------------------------------- #
# Phase B — injection: `compose_soul` (nodes.py) is the pure decision function;
# `make_agent_node`'s system prompt is verified end-to-end in one integration
# test below (mirrors tests/test_nodes.py's `_make_node` harness).
# --------------------------------------------------------------------------- #


def _flavour(persona: str = "You are a rigorous research assistant.", name: str = "research"):
    from ziro.core.flavours import FlavourManifest

    return FlavourManifest(
        name=name,
        description="d",
        default_agent="researcher",
        persona=persona,
    )


def test_compose_soul_flavour_leads_with_role_note():
    from ziro.graph.nodes import compose_soul

    fl = _flavour()
    result = compose_soul("You are a helpful life coach.", fl, True)

    assert result.startswith("You are a rigorous research assistant.")
    assert (
        "Your role in this research workspace: You are a helpful life coach."
        in result
    )


def test_compose_soul_no_flavour_returns_agent_soul_unchanged():
    from ziro.graph.nodes import compose_soul

    result = compose_soul("You are a helpful life coach.", None, True)

    assert result == "You are a helpful life coach."


def test_compose_soul_no_flavour_ctx_returns_agent_soul_unchanged():
    """Subagent child configs never carry `flavour` — even with a persona'd
    flavour active process-wide, a subagent keeps its own soul."""
    from ziro.graph.nodes import compose_soul

    fl = _flavour()
    result = compose_soul("You are a helpful life coach.", fl, False)

    assert result == "You are a helpful life coach."


def test_compose_soul_empty_agent_soul_omits_role_line():
    from ziro.graph.nodes import compose_soul

    fl = _flavour()
    result = compose_soul("", fl, True)

    assert result == "You are a rigorous research assistant."
    assert "Your role in this" not in result


def test_compose_soul_flavour_without_persona_returns_agent_soul_unchanged():
    """A flavour with no persona.md (persona == "") behaves like no flavour."""
    from ziro.graph.nodes import compose_soul

    fl = _flavour(persona="")
    result = compose_soul("You are a helpful life coach.", fl, True)

    assert result == "You are a helpful life coach."


def test_make_agent_node_prompt_uses_flavour_persona_on_top_level_turn(
    monkeypatch, tmp_path
):
    """End-to-end: make_agent_node's assembled system prompt leads with the
    active flavour's persona + a role note, when the turn's config carries
    `flavour` (top-level turns only)."""
    monkeypatch.chdir(tmp_path)

    from langchain_core.messages import HumanMessage, SystemMessage

    import ziro.core.config as config

    importlib.reload(config)

    import ziro.graph.nodes as nodes_mod

    importlib.reload(nodes_mod)

    from tests.test_nodes import _make_node

    node, fake_llm = _make_node(
        nodes_mod,
        tmp_path,
        agent_config={"soul_prompt": "You are a helpful life coach."},
    )

    from ziro.core.flavour_runtime import set_active_flavour

    set_active_flavour(_flavour())

    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    node(state, {"configurable": {"user_id": "u1", "flavour": "research"}})

    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    assert "You are a rigorous research assistant." in system_msg.content
    assert (
        "Your role in this research workspace: You are a helpful life coach."
        in system_msg.content
    )
