"""The ``skills`` context provider (C2 slot) over ``SkillLibrary.context_snapshot``:

a non-legacy agent's skill catalog rides the context channel with per-turn
pinning, a scoped child renders its own view, and a store-backed source added
after build shows up on the next turn (success criterion 3).
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.context.skills import SkillsContextProvider
from ziro.context.types import ContextSnapshot
from ziro.profiles.spec_profile import SpecProfile
from ziro.sources import MappingSource, SkillLibrary
from ziro.spec import AgentSpec

PDF_MD = "---\nname: pdf\ndescription: Make PDFs\n---\nUse reportlab.\n"
NEW_MD = "---\nname: new\ndescription: New skill\n---\nNew skill body.\n"
LIB = SkillLibrary([MappingSource({"skills/pdf/SKILL.md": PDF_MD, "skills/new/SKILL.md": NEW_MD})])


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


@pytest.fixture(autouse=True)
def _no_heavy_warmup(monkeypatch):
    from ziro.core.embeddings import EmbeddingsProvider

    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def turn(profile, cfg):
    from ziro.context.types import TurnContext

    return TurnContext(config=cfg, profile=profile, user_message="hi", todos=[])


def prof(mode):
    return SpecProfile(AgentSpec(skill_discovery=mode, sources=()))


def prof_limits(mode, limits):
    return SpecProfile(AgentSpec(skill_discovery=mode, sources=(), skill_catalog_limits=limits))


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


def _sent_text(llm):
    return "\n".join(str(m.content) for m in llm.invoke.call_args[0][0])


async def test_legacy_returns_none():
    got = await SkillsContextProvider().snapshot(
        turn(prof("legacy"), {"configurable": {"skill_library": LIB}})
    )
    assert got is None


async def test_snapshot_maps_fields():
    s = await SkillsContextProvider().snapshot(
        turn(prof("catalog"), {"configurable": {"skill_library": LIB}})
    )
    want = LIB.context_snapshot(None, "catalog", (30, 6000), None)
    assert (s.key, s.version, s.text, s.ids) == ("skills", want.version, want.text, ("new", "pdf"))


async def test_plugin_active_ids_resolve_off_the_event_loop(monkeypatch):
    import threading

    import ziro.plugins.discovery as discovery

    seen: list[int] = []

    def _spy(cfg):
        seen.append(threading.get_ident())
        return None

    monkeypatch.setattr(discovery, "active_ids_from_configurable", _spy)
    await SkillsContextProvider().snapshot(
        turn(prof("catalog"), {"configurable": {"skill_library": LIB}})
    )
    assert seen and seen[0] != threading.get_ident()


async def test_scoped_child_renders_its_view():
    s = await SkillsContextProvider().snapshot(
        turn(prof("catalog"), {"configurable": {"skill_library": LIB.scoped({"pdf"})}})
    )
    assert s.ids == ("pdf",)


async def test_scoped_skills_key_filters_unscoped_library():
    s = await SkillsContextProvider().snapshot(
        turn(
            prof("catalog"),
            {"configurable": {"skill_library": LIB, "scoped_skills": ["pdf"]}},
        )
    )
    assert s.ids == ("pdf",)


async def test_diff_against_pin_rebuilt_snapshot():
    s = await SkillsContextProvider().snapshot(
        turn(prof("catalog"), {"configurable": {"skill_library": LIB}})
    )
    prev = ContextSnapshot("skills", "old", "- pdf: Make PDFs", ids=("pdf",))
    assert s.diff(prev) == "skills added: new"
    assert s.diff(ContextSnapshot("skills", s.version, s.text, ids=s.ids)) is None


async def test_auto_flip_to_search_sends_full_text():
    s = await SkillsContextProvider().snapshot(
        turn(prof_limits("auto", (1, 6000)), {"configurable": {"skill_library": LIB}})
    )
    assert (
        s.diff(ContextSnapshot("skills", "old", "- pdf: Make PDFs", ids=("pdf",)))
        == s.text
        == "2 skills available; call search_skills before producing any artifact"
    )


def test_store_source_agent_lists_and_refreshes(tmp_path):
    from ziro import create_agent
    from ziro.sources import StoreSource

    store = InMemoryStore()
    ns = ("acme", "skills")
    StoreSource.put(
        store, ns, "skills/acme-report/SKILL.md",
        "---\nname: acme-report\ndescription: Acme quarterly report\n---\nBody\n",
    )
    StoreSource.put(
        store, ns, "agents/helper.agent.md",
        "---\nname: helper\ndescription: helps\n---\nYou help.\n",
    )
    llm = _fake_llm()
    agent = create_agent(
        llm=llm, memory=InMemoryStore(), checkpointer=MemorySaver(),
        sources=[StoreSource(store, ns, ttl=0)], skill_discovery="auto",
    )
    try:
        agent.chat("hi", user="alice")
        assert "acme-report" in _sent_text(llm)
        spawn = agent._runner._registry.get(["subagent:spawn_subagent"])[0]
        assert "helper: helps" in spawn.description
        StoreSource.put(
            store, ns, "skills/acme-memo/SKILL.md",
            "---\nname: acme-memo\ndescription: Memo\n---\nBody\n",
        )
        agent.chat("again")
        assert "acme-memo" in _sent_text(llm)
    finally:
        agent.close()
