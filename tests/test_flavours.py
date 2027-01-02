"""F22 — flavours: layered resolution, apply, init --flavour, /flavour dispatch."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import cast

import pytest

from ziro.capabilities.manager import CapabilityManager
from ziro.core import agent_profiles as ap
from ziro.core.flavours import FlavourManifest, load_flavour


# --- bundled manifests are valid -------------------------------------------


def test_bundled_flavours_resolve(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    names = set(ap.list_flavour_names())
    assert {"chat", "research", "safe"} <= names


def test_bundled_flavours_reference_real_ids(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    real_agents = {p.agent_id for p in ap.all_agent_profiles()}
    caps = {"voice-local", "guardrails-local", "shell", "webfetch", "fs_write"}
    for man in ap.all_flavours():
        assert man.default_agent in real_agents, man.name
        for c in man.capabilities:
            assert c in caps, (man.name, c)


def test_all_flavours_skips_reserved_directory_names(monkeypatch, tmp_path) -> None:
    root = tmp_path / "flavours"
    reserved = root / "_ws"
    reserved.mkdir(parents=True)
    (reserved / "flavour.yaml").write_text("name: _ws\n", encoding="utf-8")
    ordinary = root / "custom"
    ordinary.mkdir()
    (ordinary / "flavour.yaml").write_text("name: custom\n", encoding="utf-8")
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [tmp_path])

    assert [flavour.name for flavour in ap.all_flavours()] == ["custom"]


# --- layered resolution -----------------------------------------------------


def test_project_flavour_shadows_bundled(monkeypatch, tmp_path) -> None:
    proj = tmp_path / "proj"
    fdir = proj / ".ziro" / "flavours"
    (fdir / "research").mkdir(parents=True)
    (fdir / "research" / "flavour.yaml").write_text(
        "name: research\ndescription: PROJECT research\ndefault_agent: default\n"
    )
    (fdir / "myflavour").mkdir(parents=True)
    (fdir / "myflavour" / "flavour.yaml").write_text(
        "name: myflavour\ndefault_agent: default\n"
    )
    monkeypatch.setenv("ZIRO_PROJECT", str(proj))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    assert ap.get_flavour("research").description != "PROJECT research"  # not until the project is trusted
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")
    man = ap.get_flavour("research")
    assert man.description == "PROJECT research"  # project shadows bundled
    assert "myflavour" in ap.list_flavour_names()  # project-only added


def test_get_flavour_unknown_raises(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    with pytest.raises(ValueError):
        ap.get_flavour("does-not-exist")


def test_malformed_manifest_degrades(tmp_path) -> None:
    d = tmp_path / "broken"
    d.mkdir()
    p = d / "flavour.yaml"
    p.write_text(": : not yaml : :\n")
    man = load_flavour(p)
    assert man.name == "broken"      # folder-name fallback
    assert man.default_agent == "default"
    assert man.capabilities == ()


def test_manifest_carries_provider_and_effort(tmp_path) -> None:
    d = tmp_path / "x"
    d.mkdir()
    p = d / "flavour.yaml"
    p.write_text(
        "name: x\ndefault_agent: default\nmodel: m\nprovider: openrouter\n"
        "reasoning_effort: low\n"
    )
    man = load_flavour(p)
    assert (man.model, man.provider, man.reasoning_effort) == ("m", "openrouter", "low")


def test_reserved_flavour_name_rejected(tmp_path) -> None:
    folder = tmp_path / "_ws"
    folder.mkdir()
    manifest = folder / "flavour.yaml"
    manifest.write_text("default_agent: default\n")
    with pytest.raises(ValueError, match="reserved"):
        load_flavour(manifest)


# --- apply_flavour (manager + session stubbed) -----------------------------


class _StubState:
    def __init__(self, ready: bool) -> None:
        self.ready = ready


class _StubAdd:
    def __init__(self, ready: bool) -> None:
        self.state = _StubState(ready)


class _StubManager:
    def __init__(self, ready: bool = True) -> None:
        self.ready = ready
        self.overrides: list = []
        self.added: list = []

    def apply_policy_override(self, agent_id, policy_file, key, value):
        self.overrides.append((agent_id, policy_file, key, value))

    def add(self, cap_id, *, mode="auto"):
        self.added.append((cap_id, mode))
        return _StubAdd(self.ready)


class _StubSession:
    def __init__(self) -> None:
        self.calls: list = []

    async def rebuild_for_agent(self, agent_id):
        self.calls.append(("agent", agent_id))

    async def rebuild_for_model(self, model, provider=None):
        self.calls.append(("model", model))

    async def rebuild_for_effort(self, effort):
        self.calls.append(("effort", effort))


def test_apply_flavour_order_and_swap() -> None:
    from ziro.core.flavour_apply import apply_flavour

    man = FlavourManifest(
        name="research", description="", default_agent="researcher",
        capabilities=("webfetch", "shell"),
        policies={"researcher/guardrails_policy.yaml": {"enabled": False}},
        model="m", reasoning_effort="low",
    )
    session, manager = _StubSession(), _StubManager(ready=True)
    result = asyncio.run(
        apply_flavour(man, session, cast(CapabilityManager, manager), mode="auto")
    )
    assert manager.overrides == [("researcher", "guardrails_policy.yaml", "enabled", False)]
    assert [a[0] for a in manager.added] == ["webfetch", "shell"]
    # agent swap first, then model + effort (C9)
    assert session.calls == [("agent", "researcher"), ("model", "m"), ("effort", "low")]
    assert result.pending == []


def test_apply_flavour_unavailable_capability_still_swaps() -> None:
    from ziro.core.flavour_apply import apply_flavour

    man = FlavourManifest(
        name="voice-assistant", description="", default_agent="default",
        capabilities=("voice-local",),
    )
    session, manager = _StubSession(), _StubManager(ready=False)  # guided / not ready
    result = asyncio.run(apply_flavour(man, session, cast(CapabilityManager, manager)))
    assert result.pending == ["voice-local"]
    assert ("agent", "default") in session.calls  # swap still happened (no hard-fail)


# --- init --flavour ---------------------------------------------------------


def test_init_flavour_seeds_and_overrides(monkeypatch, tmp_path) -> None:
    # A project-layer flavour (independent of whichever bundled flavours ship)
    # so this test keeps covering init_project's per-agent `policies` merge
    # regardless of the bundled set (chat/research/safe carry no top-level
    # `policies`, only `shared_policies`, which init_project does not read).
    home = tmp_path / "nouser"
    proj = tmp_path / "proj"
    fdir = proj / ".ziro" / "flavours" / "myflavour"
    fdir.mkdir(parents=True)
    (fdir / "flavour.yaml").write_text(
        "name: myflavour\ndefault_agent: researcher\nagents: [researcher]\n"
        "policies:\n  researcher/shell_policy.yaml:\n    enabled: true\n    mode: host\n"
        "    timeout_s: 999\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ZIRO_HOME", str(home))
    monkeypatch.setenv("ZIRO_PROJECT", str(proj))
    from ziro_cli.cli.init import init_project
    import yaml

    target = tmp_path / "target"
    root = init_project(target, flavour="myflavour")
    # seeded from the flavour's default_agent (researcher) as one settings.yaml
    settings = yaml.safe_load((root / "agents" / "researcher" / "settings.yaml").read_text())
    reg = yaml.safe_load((root / "agents" / "registry.yaml").read_text())
    assert reg["default"] == "researcher"
    # the flavour's per-agent shell override merged into the settings.yaml `shell`
    # section (a split shell_policy.yaml would be shadowed by the copied section).
    shell = settings["shell"]
    assert shell["enabled"] is True
    assert shell["mode"] == "host"
    assert shell["timeout_s"] == 999


# --- shared_policies (Phase A / flavour-core) -------------------------------


def test_shared_policies_parsed(tmp_path):
    from ziro.core.flavours import load_flavour
    p = tmp_path / "x.yaml"
    p.write_text(
        "name: x\ndescription: d\ndefault_agent: default\n"
        "agents: [default]\n"
        "shared_policies:\n  guardrails_policy.yaml:\n    enable_input_guard: true\n",
        encoding="utf-8",
    )
    m = load_flavour(p)
    assert m.shared_policies == {"guardrails_policy.yaml": {"enable_input_guard": True}}


def test_bundled_flavours_are_chat_research_safe():
    from ziro.core.agent_profiles import all_flavours
    names = {f.name for f in all_flavours()}
    assert {"chat", "development", "engineering", "research", "safe"} <= names
    research = next(f for f in all_flavours() if f.name == "research")
    assert set(research.agents) == {"researcher", "analyst", "writer"}


def test_development_flavour_opens_on_the_coder():
    """`development` is the coding-agent workspace: same team as engineering,
    but a bare `--flavour development` lands on the agent that can write code
    (engineering's PM default answered a one-line bug with a bug report)."""
    from ziro.core.agent_profiles import flavour_agents, get_flavour

    fl = get_flavour("development")
    assert fl.default_agent == "coder"
    assert set(flavour_agents("development")) == {"coder", "architect", "product_manager"}


def test_coder_ships_long_turn_limits():
    """The bundled coder must outlast long sequential work: the 80-step default
    stopped a 20-module fix at ~40 tool rounds (docs/planning/31, G1)."""
    from ziro.core.agent_profiles import get_agent_profile

    prof = get_agent_profile("coder")
    tools = prof.load_tool_policy()
    assert tools.recursion_limit and tools.recursion_limit >= 400
    # The hard budget must land before the step limit (~2 steps per round), so
    # the turn ends with a real summary instead of the cut-off notice.
    assert tools.hard_tool_round_budget and tools.hard_tool_round_budget * 2 < tools.recursion_limit
    assert prof.load_subagent_policy().child_recursion_count_default >= 120


def test_coder_has_plan_and_auto_modes():
    """`ziro -p --mode auto` and Shift+Tab need the coder to define the modes;
    without them --mode auto silently fell back to the default."""
    from ziro.core.agent_profiles import get_agent_profile

    modes = get_agent_profile("coder").load_modes_config()
    assert modes.enabled
    assert {"normal", "plan", "auto", "ask"} <= {m.name for m in modes.modes}
    assert modes.by_name("auto").preset == "auto"
