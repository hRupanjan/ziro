from ziro.core.agent_md import AgentDefinition, parse_agent_md, parse_agent_md_text
from ziro.core.agent_profiles import _load_subagent_md, subagent_profile

TEXT = "---\nname: H\ntools: [rag:search_skills]\n---\nBody line\n"


def test_parse_text_matches_file_and_degrades(tmp_path):
    (tmp_path / "h.agent.md").write_text(TEXT, encoding="utf-8")
    expected = ({"name": "H", "tools": ["rag:search_skills"]}, "Body line")
    assert parse_agent_md_text(TEXT) == parse_agent_md(tmp_path / "h.agent.md") == expected
    assert parse_agent_md_text("---\nname: [\n---\nbody") == ({}, "body")


def test_profile_from_definition():
    fm: dict[str, object] = {"name": "Helper", "soul": "calm", "tools": ["rag:search_skills"],
                             "namespaces": ["fs"], "skills": ["pdf"], "model": "m/x", "provider": "anthropic"}
    d = AgentDefinition(fm, "You are helper.", "mapping:test")
    p = subagent_profile("helper", fm, definition=d)
    assert p.agent_md_path is None and p.definition is d
    assert (p.load_agent_config().system_prompt, p.load_agent_config().soul_prompt) == ("You are helper.", "calm")
    assert p.load_tool_policy().core_tools == ["rag:search_skills", "fs"]
    assert p.skills == ["pdf"] and (p.model, p.provider) == ("m/x", "anthropic")


def test_load_subagent_md_still_disk_backed(tmp_path):
    (tmp_path / "h.agent.md").write_text(TEXT, encoding="utf-8")
    p = _load_subagent_md(tmp_path / "h.agent.md")
    assert (p.agent_id, p.agent_md_path, p.definition) == ("h", tmp_path / "h.agent.md", None)
    assert p.load_agent_config().system_prompt == "Body line"
