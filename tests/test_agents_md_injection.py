from langchain_core.messages import HumanMessage, SystemMessage


def _system_of(fake_llm):
    msgs = fake_llm.invoke.call_args[0][0]
    return next(m for m in msgs if isinstance(m, SystemMessage))


def test_agents_md_injected_on_top_level_turn(tmp_path, monkeypatch):
    import importlib
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text("PROJECT RULE: cite sources.", encoding="utf-8")
    (tmp_path / ".ziro").mkdir()  # make tmp_path a project root for resolve_workspace_root

    import ziro.core.paths as paths
    importlib.reload(paths)
    import ziro.graph.nodes as nodes
    importlib.reload(nodes)
    from tests.test_nodes import _make_node

    node, fake_llm = _make_node(nodes, tmp_path)
    state = {"messages": [HumanMessage(content="hi")], "active_tools": []}
    node(state, {"configurable": {"user_id": "u1"}})  # no scoped_skills → top-level
    assert "PROJECT RULE: cite sources." in _system_of(fake_llm).content


def test_agents_md_skipped_for_subagent(tmp_path, monkeypatch):
    import importlib
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text("PROJECT RULE: cite sources.", encoding="utf-8")
    (tmp_path / ".ziro").mkdir()

    import ziro.core.paths as paths
    importlib.reload(paths)
    import ziro.graph.nodes as nodes
    importlib.reload(nodes)
    from tests.test_nodes import _make_node

    node, fake_llm = _make_node(nodes, tmp_path)
    state = {"messages": [HumanMessage(content="hi")], "active_tools": []}
    node(state, {"configurable": {"user_id": "u1", "scoped_skills": ["deep-research"]}})
    assert "PROJECT RULE" not in _system_of(fake_llm).content
