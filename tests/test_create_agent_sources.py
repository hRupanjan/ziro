"""create_agent / AgentSpec host sources (embeddable sources 2.3, 4.3):

``sources=`` / ``skills=`` / ``agents=`` and their order, the explicit empty set,
the skill-discovery modes and catalog limits, the run-config skill library, and
the neutral non-legacy skills wording in ``BASE_SYSTEM``.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.profiles.spec_profile import SpecProfile
from ziro.sources import DirectorySource, MappingSource, default_skill_library, default_subagent_library
from ziro.spec import AgentSpec

PDF_MD = "---\nname: pdf\ndescription: Make PDFs\n---\nUse reportlab.\n"
CFG = {"configurable": {"thread_id": "t1", "user_id": "u1", "agent_id": "custom"}}


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


@pytest.fixture(autouse=True)
def _no_heavy_warmup(monkeypatch):
    from ziro.core.embeddings import EmbeddingsProvider

    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


def _build(spec, llm, monkeypatch):
    import ziro.graph.graph as graph_mod
    from ziro.tools.bootstrap import build_local_registry

    store = InMemoryStore()
    profile = SpecProfile(spec)
    registry = build_local_registry(store, profile=profile)
    graph = graph_mod.build_graph(llm, store, MemorySaver(), registry=registry, profile=profile)
    return graph, registry


def test_path_in_sources_is_type_error(tmp_path):
    from ziro import create_agent

    with pytest.raises(TypeError, match="sources= takes Source objects"):
        create_agent(sources=[str(tmp_path)])


def test_source_in_skills_is_type_error():
    from ziro import create_agent

    with pytest.raises(TypeError, match="skills= takes directory paths"):
        create_agent(skills=[MappingSource({})])


def test_missing_directory_is_value_error(tmp_path):
    from ziro import create_agent

    with pytest.raises(ValueError, match="does not exist"):
        create_agent(skills=[tmp_path / "nope"])
    with pytest.raises(ValueError, match="does not exist"):
        create_agent(sources=[DirectorySource(tmp_path / "nope")])


def test_new_kwargs_are_exclusive_with_spec(tmp_path):
    from ziro import create_agent

    with pytest.raises(ValueError, match="either spec="):
        create_agent(spec=AgentSpec(), skill_discovery="auto")


def test_bad_discovery_and_limits():
    from ziro import create_agent

    with pytest.raises(ValueError, match="skill_discovery must be one of"):
        create_agent(skill_discovery="all")
    with pytest.raises(ValueError, match="skill_catalog_limits"):
        create_agent(skill_catalog_limits=(0, 10))


def test_no_new_args_uses_default_pair():
    p = SpecProfile(AgentSpec())
    assert p.skill_library is default_skill_library()
    assert p.subagent_library is default_subagent_library()
    assert p.skill_discovery == "legacy"


def test_empty_sources_is_an_explicit_empty_set():
    p = SpecProfile(AgentSpec(sources=()))
    assert p.skill_library is not default_skill_library()
    assert p.skill_library.catalog() == []


def test_order_is_sources_then_skills_then_agents(tmp_path):
    (tmp_path / "pdf").mkdir()
    (tmp_path / "pdf" / "SKILL.md").write_text(PDF_MD)
    m = MappingSource({"skills/pdf/SKILL.md": PDF_MD})
    p = SpecProfile(AgentSpec(sources=(m,), skills=(tmp_path,)))
    assert [x.source_id for x in p.skill_library.catalog()] == [m.id]


def test_code_spec_child_visible_in_subagent_library():
    p = SpecProfile(AgentSpec(agents=(AgentSpec(name="helper", description="helps"),)))
    assert p.subagent_library.profile("helper").description == "helps"


def test_limits_default_on_both_profiles():
    from ziro.core.agent_profiles import get_agent_profile

    assert SpecProfile(AgentSpec()).skill_catalog_limits == (30, 6000)
    assert get_agent_profile("default").skill_catalog_limits == (30, 6000)


def test_runner_config_carries_profile_library(tmp_path):
    from ziro import create_agent

    m = MappingSource({"skills/pdf/SKILL.md": PDF_MD})
    agent = create_agent(
        llm=_fake_llm(), memory=InMemoryStore(), checkpointer=MemorySaver(),
        user="alice", sources=[m],
    )
    try:
        lib = agent._runner._build_config()["configurable"]["skill_library"]
        assert lib is agent._runner.profile.skill_library
        assert [x.skill_id for x in lib.catalog()] == ["pdf"]
        assert agent.graph.config["configurable"]["skill_library"] is lib
    finally:
        agent.close()


def test_base_system_has_wording_anchors():
    from ziro.graph.nodes import BASE_SYSTEM

    lines = BASE_SYSTEM.splitlines()
    assert any(l.startswith("Skills first:") for l in lines)
    assert any(l.startswith("- search_skills:") for l in lines)


def test_legacy_wording_is_identity():
    from ziro.graph.nodes import BASE_SYSTEM, skill_discovery_wording

    assert skill_discovery_wording(BASE_SYSTEM, "legacy") is BASE_SYSTEM


async def test_non_legacy_system_prompt_uses_neutral_wording(monkeypatch):
    from ziro.graph.nodes import LOAD_SKILL_CORE_LINE, SKILLS_NEUTRAL_LINE

    llm = _fake_llm()
    graph, _ = _build(AgentSpec(skill_discovery="catalog", sources=()), llm, monkeypatch)
    await graph.ainvoke({"messages": [HumanMessage(content="hi")]}, CFG)
    sys_text = next(
        m for m in llm.invoke.call_args[0][0] if isinstance(m, SystemMessage)
    ).content
    assert SKILLS_NEUTRAL_LINE in sys_text
    assert LOAD_SKILL_CORE_LINE in sys_text
    assert "Skills first: before producing any artifact" not in sys_text
