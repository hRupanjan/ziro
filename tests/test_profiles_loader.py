"""Monorepo phase 3 — ziro.profiles.load: YAML agents parse into AgentSpec, and a
SpecProfile over the loaded spec matches the real AgentProfile (spec §5's
YAML-loader equivalence for the shipped agents)."""
from __future__ import annotations

from pathlib import Path

import pytest


SHIPPED = ["default", "researcher", "researcher_docker"]


@pytest.mark.parametrize("agent_id", SHIPPED)
def test_loader_equivalence_shipped_agents(agent_id):
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.profiles import load
    from ziro.profiles.spec_profile import SpecProfile

    real = get_agent_profile(agent_id)
    sp = SpecProfile(load(agent_id))

    real_pol = real.load_tool_policy()
    spec_pol = sp.load_tool_policy()
    for key in ("core_tools", "search_k", "max_active", "denylist"):
        assert spec_pol[key] == real_pol[key], key

    assert sp.load_policies() == real.load_policies()
    assert sp.load_compaction_config() == real.load_compaction_config()
    assert sp.load_permissions() == real.load_permissions()
    assert sp.load_subagent_policy() == real.load_subagent_policy()
    assert sp.load_hooks_config() == real.load_hooks_config()
    assert sp.load_mcp_config()["servers"] == real.load_mcp_config()["servers"]
    assert sp.load_memory_config() == real.load_memory_config()

    real_cfg = real.load_agent_config()
    spec_cfg = sp.load_agent_config()
    for key in ("system_prompt", "soul_prompt", "intro"):
        assert spec_cfg.get(key) == real_cfg.get(key) or (
            not spec_cfg.get(key) and not real_cfg.get(key)
        ), key
    assert list(spec_cfg.get("fallback_messages", [])) == list(
        real_cfg.get("fallback_messages", []) or []
    )


def test_loader_carries_identity_and_model():
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.profiles import load

    real = get_agent_profile("default")
    spec = load("default")
    assert spec.name == "default"
    assert spec.llm == real.model  # model id string or None → env default
    assert spec.reasoning_effort == real.reasoning_effort


def test_loader_accepts_a_folder_path(tmp_path):
    from ziro.profiles import load

    agent_dir = tmp_path / "myagent"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text("name: My Agent\ndescription: d\nmodel: m/x\n")
    (agent_dir / "agent_config.yaml").write_text("system_prompt: FROM_FOLDER\n")
    spec = load(agent_dir)
    assert spec.name == "myagent"
    assert spec.llm == "m/x"
    assert spec.system_prompt == "FROM_FOLDER"


def test_loaded_spec_round_trips_through_create_agent():
    from ziro import create_agent
    from ziro.profiles import load

    agent = create_agent(spec=load("default"))
    try:
        assert agent._spec.name == "default"
    finally:
        agent.close()


def test_agent_id_wins_over_cwd_dir_shadow(tmp_path, monkeypatch):
    """A cwd-relative dir named like a registry id must not shadow the
    registry — the registry is authoritative for str ids."""
    from ziro.profiles import load

    shadow_dir = tmp_path / "default"
    shadow_dir.mkdir()
    (shadow_dir / "meta.yaml").write_text("name: SHADOW\n")
    (shadow_dir / "agent_config.yaml").write_text("system_prompt: SHADOWED\n")

    monkeypatch.chdir(tmp_path)
    spec = load("default")
    assert spec.system_prompt != "SHADOWED"
    assert spec.name == "default"


def test_str_path_fallback_for_unregistered_dir(tmp_path, monkeypatch):
    """A str that isn't a known registry id but does resolve to a cwd-relative
    dir should still fall back to the folder branch."""
    from ziro.profiles import load

    agent_dir = tmp_path / "notanagent"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text("name: N\n")
    (agent_dir / "agent_config.yaml").write_text("system_prompt: FROM_STR_PATH\n")

    monkeypatch.chdir(tmp_path)
    spec = load("notanagent")
    assert spec.system_prompt == "FROM_STR_PATH"


def test_unknown_id_raises(tmp_path, monkeypatch):
    from ziro.profiles import load

    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError):
        load("no-such-agent-anywhere")


def test_folder_missing_meta_yaml(tmp_path):
    """A folder Path with no meta.yaml should degrade to library defaults,
    not raise."""
    from ziro.profiles import load

    agent_dir = tmp_path / "bare"
    agent_dir.mkdir()
    (agent_dir / "agent_config.yaml").write_text("system_prompt: FROM_BARE_FOLDER\n")

    spec = load(agent_dir)
    assert spec.name == "bare"
    assert spec.llm is None
    assert spec.system_prompt == "FROM_BARE_FOLDER"


def test_folder_named_like_shipped_agent_is_self_contained(tmp_path):
    """A folder that happens to share a name with a shipped agent (e.g.
    'researcher') must NOT inherit that shipped agent's permissions/subagent
    policy/hooks via the layered registry — the folder branch is self-contained:
    folder files, or plain library defaults, never layer fallback."""
    from ziro.core.config import load_permissions_policy, load_subagent_policy
    from ziro.profiles import load

    agent_dir = tmp_path / "researcher"
    agent_dir.mkdir()
    (agent_dir / "agent_config.yaml").write_text("system_prompt: ISOLATED\n")

    spec = load(agent_dir)
    assert spec.system_prompt == "ISOLATED"
    assert spec.permissions == load_permissions_policy(Path("__no_such_file__.yaml"))
    assert spec.subagents == load_subagent_policy(Path("__no_such_file__.yaml"))


def test_nonexistent_path_raises(tmp_path):
    from ziro.profiles import load

    with pytest.raises(FileNotFoundError):
        load(tmp_path / "missing-dir")


def test_load_carve_out_leaves_plugins_off_even_when_the_real_profile_permits(
    monkeypatch, tmp_path
):
    """Task 9 requirement A: ``from_profile()`` deliberately does NOT thread
    ``plugins`` through (unlike every other AgentSpec-modeled, YAML-parseable
    field asserted in ``test_loader_equivalence_shipped_agents`` above) —
    threading it would set ``spec.plugins`` to a non-None *unset* PluginConfig
    on a missing ``plugin_config.yaml``, which ``SpecProfile.load_plugin_config``
    would then return instead of its own ``PluginConfig(enabled=False)`` default,
    inverting SDK-default-off for the ``load()`` path.

    Proven non-vacuously: the REAL shipped agent's ``load_plugin_config()`` is
    forced to report ``enabled=True`` (standing in for "a plugin_config.yaml on
    disk turns plugins on for this agent") and the loaded spec must still not
    see it."""
    import ziro.core.agent_profiles as ap
    import ziro.core.config as config_mod
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.profiles import load
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import PluginConfig

    monkeypatch.setattr(
        config_mod, "load_plugin_config", lambda path: PluginConfig(enabled=True)
    )
    # final-review Finding 1 fix: AgentProfile.load_plugin_config() now refuses to
    # read _resolve()'s cwd-relative fallback (no bundled/project/user layer ships
    # this file for "researcher"). Stand in for a REAL layer supplying the file
    # (an absolute resolved path) so this sanity check still proves the "a file
    # genuinely enables plugins" premise, rather than tripping the new guard.
    _orig_resolve = ap.AgentProfile._resolve

    def _resolve_with_absolute_plugin_config(self, filename):
        if filename == "plugin_config.yaml":
            return tmp_path / "plugin_config.yaml"
        return _orig_resolve(self, filename)

    monkeypatch.setattr(ap.AgentProfile, "_resolve", _resolve_with_absolute_plugin_config)

    real = get_agent_profile("researcher")
    assert real.load_plugin_config().enabled is True  # sanity: the "file" IS read

    spec = load("researcher")
    assert spec.plugins is None  # from_profile() never threads it

    assert SpecProfile(spec).load_plugin_config().enabled is False


def test_load_is_flavour_independent(monkeypatch):
    """A load() call must never bake in the process's active flavour, and must
    restore whatever flavour was active before it ran."""
    from ziro.core.agent_profiles import get_flavour
    from ziro.core.flavour_runtime import active_flavour, set_active_flavour
    from ziro.profiles import load

    research = get_flavour("research")
    set_active_flavour(None)
    try:
        spec_no_flavour = load("researcher")

        set_active_flavour(research)
        spec_with_flavour = load("researcher")
        assert active_flavour() is research  # restored to what was active before this load()

        assert spec_with_flavour.guardrail_policy == spec_no_flavour.guardrail_policy
    finally:
        set_active_flavour(None)
