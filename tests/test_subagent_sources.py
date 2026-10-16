import os

from langgraph.store.memory import InMemoryStore

from tests.test_subagents import _config, _FakeChildGraph, _policy
from ziro.sources import DirectorySource, MappingSource, SkillLibrary, SubagentLibrary
from ziro.subagents import orchestrator
from ziro.subagents.orchestrator import SpawnContext
from ziro.tools.registry import ToolRegistry


def _helper(body: str, extra: str = "") -> MappingSource:
    return MappingSource({"agents/helper.agent.md": f"---\nname: Helper\ndescription: helps\n{extra}---\n{body}"})


def _skills(*ids: str) -> SkillLibrary:
    return SkillLibrary([MappingSource({f"skills/{i}/SKILL.md": i for i in ids})])


def _ctx(subagents=None, skills=None):
    return SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None, registry=ToolRegistry(),
                        subagents=subagents, skills=skills)


def _builds(monkeypatch) -> list[tuple[object, _FakeChildGraph]]:
    built: list[tuple[object, _FakeChildGraph]] = []

    def fake_build(llm, store, cp, *, registry, profile, **kw):
        built.append((profile, _FakeChildGraph()))
        return built[-1][1]

    monkeypatch.setattr(orchestrator, "build_graph", fake_build)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())
    monkeypatch.setattr(orchestrator, "resolve_subagent_run_config", lambda *a, **k: (["test/model"], None))
    orchestrator.reset_subagent_cache()
    return built


def _graph(lib, model="test/model"):
    return orchestrator.get_child_graph("helper", set(), store=InMemoryStore(), checkpointer=None,
                                        registry=ToolRegistry(), provider="openrouter", model=model, subagents=lib)


async def _spawn(agent_id, ctx):
    return await orchestrator.run_subagent(agent_id, "t", state={"subagent_runs": []}, config=_config(),
                                           spawn_ctx=ctx, policy=_policy())


def test_same_child_id_in_two_libraries(monkeypatch):
    built = _builds(monkeypatch)
    assert _graph(SubagentLibrary([_helper("You are A.")])) is not _graph(SubagentLibrary([_helper("You are B.")]))
    assert [p.load_agent_config().system_prompt for p, _ in built] == ["You are A.", "You are B."]


async def test_shared_library_children_see_parent_skills(monkeypatch):
    built = _builds(monkeypatch)
    shared = SubagentLibrary([_helper("You are helper.")])
    for skills in (_skills("alpha"), _skills("beta")):
        assert (await _spawn("helper", _ctx(shared, skills))).status == "completed"
    assert len(built) == 1
    seen = [[m.skill_id for m in c["configurable"]["skill_library"].catalog()] for _, c in built[0][1].calls]
    assert seen == [["alpha"], ["beta"]]


async def test_declared_skills_scope_and_unknown_child(monkeypatch):
    built = _builds(monkeypatch)
    parent, lib = _skills("alpha", "beta"), SubagentLibrary([_helper("x", "skills: [alpha]\n")])
    await _spawn("helper", _ctx(lib, parent))
    conf = built[0][1].calls[0][1]["configurable"]
    assert conf["skill_library"] is parent.scoped(["alpha"]) and conf["scoped_skills"] == ["alpha"]
    denied = await _spawn("nope", _ctx(lib))
    assert denied.status == "denied" and denied.summary.endswith("Children you can spawn: helper.")


def test_cache_eviction_lru_and_ownership(tmp_path, monkeypatch):
    built = _builds(monkeypatch)
    md = tmp_path / "helper.agent.md"
    md.write_text("---\nname: H\n---\nv1", encoding="utf-8")
    lib = SubagentLibrary([DirectorySource(tmp_path, layout="agents")])
    _graph(lib)
    md.write_text("---\nname: H\n---\nversion two", encoding="utf-8")
    os.utime(md, ns=(md.stat().st_atime_ns, md.stat().st_mtime_ns + 10**9))
    _graph(lib)
    assert len(built) == 2 and [k for k in orchestrator._GRAPH_CACHE if k[5] == lib.token] == [
        next(reversed(orchestrator._GRAPH_CACHE))]
    for i in range(65):
        _graph(lib, model=f"m{i}")
    assert len(orchestrator._GRAPH_CACHE) == orchestrator._GRAPH_CACHE_MAX == 64
    assert all(k[3] != "m0" for k in orchestrator._GRAPH_CACHE)
    assert all(entry[1] is lib for entry in orchestrator._GRAPH_CACHE.values())


def test_spawn_menu_uses_library():
    from ziro.subagents.tool import make_subagent_tools

    spawn = make_subagent_tools(_ctx(SubagentLibrary([_helper("x", "tools: [rag:search_skills]\n")])), _policy())[0]
    assert "Children available: helper: helps [tools: search_skills]" in spawn.description
