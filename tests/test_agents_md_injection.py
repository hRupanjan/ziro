from ziro.agents_md import AgentsMdConfig
from ziro.context.providers import AgentsMdProvider
from ziro.context.types import TurnContext


class Profile:
    agent_id = "test"
    def __init__(self, enabled=True): self.enabled = enabled
    def load_agents_md_config(self): return AgentsMdConfig(enabled=self.enabled)


async def test_agents_md_provider_reads_workspace(tmp_path, monkeypatch):
    (tmp_path / "AGENTS.md").write_text("PROJECT RULE: cite sources.", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"; elsewhere.mkdir(); monkeypatch.chdir(elsewhere)
    turn = TurnContext(config={"configurable": {"workspace": str(tmp_path)}}, profile=Profile(), user_message="hi", todos=[])
    result = await AgentsMdProvider().snapshot(turn)
    assert result is not None and "PROJECT RULE: cite sources." in result.text


async def test_agents_md_provider_includes_subagents_unless_omitted(tmp_path):
    (tmp_path / "AGENTS.md").write_text("PROJECT RULE", encoding="utf-8")
    def make(**extra):
        return TurnContext(config={"configurable": {"workspace": str(tmp_path), "subagent_depth": 1, **extra}},
                           profile=Profile(), user_message="hi", todos=[])
    assert (await AgentsMdProvider().snapshot(make())) is not None
    assert await AgentsMdProvider().snapshot(make(omit_agents_md=True)) is None
