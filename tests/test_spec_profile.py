"""Monorepo phase 3 — SpecProfile: AgentSpec → AgentProfile duck-type."""
from __future__ import annotations

from langchain_core.tools import tool

from ziro.spec import AgentSpec, Guardrails, ToolConfig
from ziro.tools.mcp_models import server_dicts


@tool
def echo(text: str) -> str:
    """Echo the input back."""
    return text


class _AllowAll:
    def prepare_input(self, rule, text):
        return text

    def batch(self, inputs):
        from ziro.guardrails.models import GuardrailDecision

        return [GuardrailDecision(allowed=True, reason="", category="") for _ in inputs]


def _sp(spec):
    from ziro.profiles.spec_profile import SpecProfile

    return SpecProfile(spec)


def test_identity_attributes():
    p = _sp(AgentSpec(name="My Bot!", description="d", llm="openai/gpt-5", reasoning_effort="low"))
    assert p.agent_id == "my-bot"
    assert p.name == "My Bot!"
    assert p.description == "d"
    assert p.enabled is True
    assert p.model == "openai/gpt-5"
    assert p.provider is None
    assert p.reasoning_effort == "low"
    assert p.skills == []
    assert p.config_dir is None
    assert p.agent_md_path is None


def test_adapter_object_llm_means_no_model_id():
    p = _sp(AgentSpec(llm=object()))
    assert p.model is None


def test_agent_config_from_spec_fields():
    p = _sp(AgentSpec(system_prompt="SP", soul_prompt="SOUL", intro="INTRO",
                      fallback_messages=("fb1",)))
    cfg = p.load_agent_config()
    assert (cfg.system_prompt, cfg.soul_prompt, cfg.intro, cfg.fallback_messages) == (
        "SP", "SOUL", "INTRO", ["fb1"],
    )
    empty = _sp(AgentSpec()).load_agent_config()
    assert (empty.system_prompt, empty.fallback_messages) == ("", None)


def test_tool_policy_qualifies_tool_objects_into_core():
    p = _sp(AgentSpec(tools=ToolConfig(core=("rag:search_rag", echo), deferred=(echo,))))
    pol = p.load_tool_policy()
    assert pol.core_tools == ["rag:search_rag", "custom:echo"]
    assert (pol.search_k, pol.max_active, pol.denylist) == (5, 20, [])
    entries = p.extra_tool_entries()
    assert entries == [(echo, "custom"), (echo, "custom")]


def test_defaults_never_read_project_yaml(tmp_path, monkeypatch):
    # Even sitting in a dir with a root tool_policy.yaml, SpecProfile ignores it.
    (tmp_path / "tool_policy.yaml").write_text("core_tools: [shell:run_shell]\nsearch_k: 99\n")
    monkeypatch.chdir(tmp_path)
    pol = _sp(AgentSpec()).load_tool_policy()
    assert pol.core_tools == []
    assert pol.search_k == 5


def test_config_object_passthrough():
    from ziro.compaction.models import CompactionConfig
    from ziro.hooks.models import HooksConfig
    from ziro.memory.models import MemoryConfig
    from ziro.permissions.models import PermissionPolicy
    from ziro.subagents.models import SpawnPolicy

    comp = CompactionConfig(enabled=False)
    perm = PermissionPolicy(default_action="deny")
    spawn = SpawnPolicy(enabled=False)
    hooks = HooksConfig(enabled=False)
    mem = MemoryConfig(enabled=False)
    p = _sp(AgentSpec(compaction=comp, permissions=perm, subagents=spawn,
                      hooks=hooks, memory=mem, mcp_servers={"srv": {"transport": "sse"}}))
    assert p.load_compaction_config() is comp
    assert p.load_permissions() is perm
    assert p.load_subagent_policy() is spawn
    assert p.load_hooks_config() is hooks
    assert p.load_memory_config() is mem
    assert server_dicts(p.load_mcp_config().servers) == {"srv": {"transport": "sse"}}


def test_library_defaults_when_omitted():
    p = _sp(AgentSpec())
    assert p.load_compaction_config().enabled is True
    assert p.load_permissions().default_action == "allow"
    assert p.load_shell_config().enabled is False        # shell stays default-OFF
    assert server_dicts(p.load_mcp_config().servers) == {}
    pol = p.load_policies()
    assert pol.input_rules == [] and pol.output_rules == []


def test_injected_guardrails_synthesize_policy():
    b_in, b_out = _AllowAll(), _AllowAll()
    p = _sp(AgentSpec(guardrails=Guardrails(input=(b_in,), output=(b_out,),
                                            refusal_message="No.")))
    pol = p.load_policies()
    assert pol.enable_input_guard is True and pol.enable_output_guard is True
    assert [r.name for r in pol.input_rules] == ["custom_input_0"]
    assert [r.backend for r in pol.input_rules] == ["custom_input_0"]
    assert [r.name for r in pol.output_rules] == ["custom_output_0"]
    assert pol.input_rules[0].refusal_message == "No."
    assert p.guardrail_backend_objects() == {"custom_input_0": b_in, "custom_output_0": b_out}


def test_injected_guardrails_disable_unused_side():
    p = _sp(AgentSpec(guardrails=Guardrails(input=(_AllowAll(),))))
    pol = p.load_policies()
    assert pol.enable_input_guard is True
    assert pol.enable_output_guard is False
