import pytest

from ziro.core.agent_profiles import AgentProfile
from ziro.profiles.spec_profile import SpecProfile
from ziro.sources import AgentMeta, DirectorySource, MappingSource, SubagentLibrary
from ziro.spec import AgentSpec

HELPER = ("---\nname: Helper\ndescription: helps\ntools: [rag:search_skills]\nskills: [pdf]\n"
          "model: m/x\nprovider: anthropic\n---\nYou are helper.")


def test_text_backed_profile():
    lib = SubagentLibrary([MappingSource({"agents/helper.agent.md": HELPER}, id="m")])
    assert lib.catalog() == [AgentMeta("helper", "Helper", "helps", True, "m", "host", None)]
    p = lib.profile("helper")
    assert isinstance(p, AgentProfile) and p.agent_md_path is None and p.definition is not None
    assert p.load_agent_config().system_prompt == "You are helper."
    assert p.load_tool_policy().core_tools == ["rag:search_skills"]
    assert p.skills == ["pdf"] and (p.model, p.provider) == ("m/x", "anthropic")
    with pytest.raises(ValueError, match=r"Unknown subagent 'nope'\. Available: helper"):
        lib.profile("nope")


def test_spec_catalog_uses_profile_metadata_and_unknown_lists_disabled():
    lib = SubagentLibrary(
        [MappingSource({"agents/off.agent.md": "---\nenabled: false\n---\noff"}, id="disk")],
        specs=[AgentSpec(name="Visible", description="spec description")],
    )
    assert [(meta.agent_id, meta.description, meta.enabled) for meta in lib.catalog()] == [
        ("visible", "spec description", True), ("off", "", False)
    ]
    assert [meta.agent_id for meta in lib.catalog(include_disabled=False)] == ["visible"]
    with pytest.raises(ValueError, match="Available: visible, off"):
        lib.profile("missing")


def test_directory_definition_stays_disk_backed(tmp_path):
    (tmp_path / "h.agent.md").write_text(HELPER, encoding="utf-8")
    p = SubagentLibrary([DirectorySource(tmp_path, layout="agents")]).profile("h")
    assert p.agent_md_path == tmp_path / "h.agent.md" and p.definition is None


def test_precedence_and_filtering():
    a = MappingSource({"agents/helper.agent.md": "---\nname: A\n---\na"}, id="a")
    b = MappingSource({"agents/helper.agent.md": "b", "agents/off.agent.md": "---\nenabled: false\n---\nx",
                       "agents/sub/x.agent.md": "x", "agents/notes.md": "x"}, id="b")
    lib = SubagentLibrary([a, b])
    assert [(m.agent_id, m.source_id) for m in lib.catalog()] == [("helper", "a"), ("off", "b")]
    assert [m.agent_id for m in lib.catalog(include_disabled=False)] == ["helper"]
    spec_lib = SubagentLibrary([a], specs=[AgentSpec(name="helper", system_prompt="spec body")])
    assert isinstance(spec_lib.profile("helper"), SpecProfile)
    assert [(m.agent_id, m.source_id) for m in spec_lib.catalog()] == [("helper", "spec")]


def test_profiles_checks_the_sources_once():
    """Startup: a version check per profile re-scanned every plugin's skills each time (~14 s on Windows)."""
    src = MappingSource({f"agents/a{i}.agent.md": "x" for i in range(5)}, id="m")
    calls = []
    version = src.version
    src.version = lambda: calls.append(1) or version()  # type: ignore[method-assign]
    assert len(SubagentLibrary([src]).profiles()) == 5
    assert len(calls) == 1
