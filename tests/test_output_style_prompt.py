from __future__ import annotations

from langchain_core.messages import HumanMessage, SystemMessage

import ziro.graph.nodes as nodes_mod
from tests.test_nodes import _make_node


def _system(node, llm, configurable: dict[str, object]) -> str:
    node({"messages": [HumanMessage(content="hi")], "active_tools": []}, {"configurable": configurable})
    content = next(m for m in llm.invoke.call_args[0][0] if isinstance(m, SystemMessage)).content
    return content if isinstance(content, str) else str(content)


def _fake_section(c):
    return "" if c.get("subagent_depth") else "\n\n## Output style: p:s\nSTYLE-BODY"


def test_main_agent_prompt_carries_the_style(monkeypatch, tmp_path):
    monkeypatch.setattr("ziro.plugins.output_styles.output_style_section", _fake_section)
    node, llm = _make_node(nodes_mod, tmp_path)
    assert "## Output style: p:s\nSTYLE-BODY" in _system(node, llm, {"user_id": "u"})


def test_child_prompt_has_no_style(monkeypatch, tmp_path):
    monkeypatch.setattr("ziro.plugins.output_styles.output_style_section", _fake_section)
    node, llm = _make_node(nodes_mod, tmp_path)
    assert "Output style" not in _system(node, llm, {"user_id": "u", "subagent_depth": 1})


def test_no_plugins_prompt_has_no_style(tmp_path):
    node, llm = _make_node(nodes_mod, tmp_path)
    assert "## Output style" not in _system(node, llm, {"user_id": "u"})


# --- the real seam: a consented plugin style reaches the main prompt ---


def _styled_plugin(d):
    """A plugin with one output style, imported the way PR 1 imports it."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    (d / "output-styles").mkdir(parents=True)
    (d / "output-styles" / "explain.md").write_text(
        "---\nname: explain\ndescription: Explains choices\n---\nREAL-STYLE-BODY\n",
        encoding="utf-8",
    )
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)))
    p.id, p.name = "local/teach", "teach"
    return p


def test_a_consented_style_reaches_the_main_prompt_only(tmp_path, monkeypatch):
    """End to end: the plugin's style body lands in the main agent's prompt, and
    a child (which evaluates its own policy) never gets it."""
    from ziro.core import trust
    from ziro.plugins import discovery
    from ziro.plugins.registry import PluginRegistry

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = tmp_path / "teach"
    p = _styled_plugin(d)
    reg = PluginRegistry()
    reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust(p.id, d)

    node, llm = _make_node(nodes_mod, tmp_path)
    cfg = {"user_id": "u", "plugins_headless": False, "output_style": "teach:explain"}
    system = _system(node, llm, cfg)
    assert "## Output style: teach:explain" in system
    assert "REAL-STYLE-BODY" in system

    node, llm = _make_node(nodes_mod, tmp_path)
    child = _system(node, llm, {**cfg, "subagent_depth": 1})
    assert "REAL-STYLE-BODY" not in child


def test_an_unconsented_style_never_reaches_the_prompt(tmp_path, monkeypatch):
    """Without the user's consent the style body is not prompt text."""
    from ziro.plugins import discovery
    from ziro.plugins.registry import PluginRegistry

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = tmp_path / "teach"
    p = _styled_plugin(d)
    reg = PluginRegistry()
    reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)

    node, llm = _make_node(nodes_mod, tmp_path)
    cfg = {"user_id": "u", "plugins_headless": False, "output_style": "teach:explain"}
    assert "REAL-STYLE-BODY" not in _system(node, llm, cfg)
