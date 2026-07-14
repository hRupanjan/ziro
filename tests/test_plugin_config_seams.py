"""TurnRunner threads the plugin gate (plugin-config Task 5)."""
import asyncio

from ziro.spec import PluginConfig


class _FakeProfile:
    agent_id = "fake"
    name = "fake"
    description = ""
    provider = None
    model = None
    reasoning_effort = None
    enabled = True
    config_dir = None
    agent_md_path = None
    skills: list = []

    def __init__(self, gate):
        self._gate = gate

    def load_plugin_config(self):
        return self._gate

    def load_attachment_config(self):
        # switch_agent() stores this; a fake profile has no real attachment
        # policy to load, so any sentinel value that isn't a real config works.
        return None


def test_runner_resolves_the_gate_once_at_build(monkeypatch):
    from ziro.runtime import runner as R

    gate = PluginConfig(enabled=True, allow=("cc/x",))
    prof = _FakeProfile(gate)
    calls = []
    orig = prof.load_plugin_config
    prof.load_plugin_config = lambda: (calls.append(1), orig())[1]  # type: ignore[method-assign]

    resolved = R._resolve_plugin_gate(prof)
    assert resolved == gate
    assert len(calls) == 1


def test_resolve_plugin_gate_tolerates_a_profile_without_the_method():
    """A third-party duck-typed profile predating this feature must not crash."""
    from ziro.runtime import runner as R

    class _Old:
        pass

    assert R._resolve_plugin_gate(_Old()) is None


def test_resolve_plugin_gate_fails_soft_on_a_raising_loader():
    from ziro.runtime import runner as R

    class _Broken:
        def load_plugin_config(self):
            raise RuntimeError("boom")

    assert R._resolve_plugin_gate(_Broken()) is None


def test_build_config_carries_the_gate(monkeypatch):
    from ziro.runtime.runner import TurnRunner

    gate = PluginConfig(enabled=True, allow=("cc/x",))
    r = object.__new__(TurnRunner)  # bypass __init__ (no LLM/store needed)
    r.thread_id = "t1"
    r.user_id = "u"
    r.profile = _FakeProfile(gate)
    r.flavour = None
    r.active_provider = "openrouter"
    r.plugin_gate = gate

    cfg = TurnRunner._build_config(r)
    assert cfg["configurable"]["plugin_gate"] == gate
    # Existing keys untouched
    assert cfg["configurable"]["thread_id"] == "t1"
    assert cfg["configurable"]["flavour"] is None


def test_switch_agent_reresolves_the_gate(monkeypatch):
    """switch_agent() must re-resolve plugin_gate for the NEW profile, not keep
    the OLD agent's gate around. If the re-resolution line were ever deleted,
    this would silently retain the previous agent's policy — a cross-agent
    plugin-policy leak with no crash and no other failing test."""
    from ziro.runtime.runner import TurnRunner

    old_gate = PluginConfig(enabled=True, allow=("cc/a",))
    new_gate = PluginConfig(enabled=False)
    old_profile = _FakeProfile(old_gate)
    old_profile.agent_id = "old-agent"
    new_profile = _FakeProfile(new_gate)
    new_profile.agent_id = "new-agent"

    monkeypatch.setattr(
        "ziro.core.agent_profiles.get_agent_profile", lambda agent_id: new_profile
    )

    r = object.__new__(TurnRunner)  # bypass __init__ (no LLM/store/graph needed)
    r.profile = old_profile
    r.plugin_gate = old_gate
    r.flavour = None  # no flavour ⇒ _flavour_safe_agent_id is a no-op
    r.thread_id = "t1"
    r.model_override = None
    r.provider_override = None
    r.active_provider = "openrouter"
    r.active_model = "some-model"

    async def _no_rebuild() -> None:
        # Stub out the heavy real build (llm/registry/MCP/graph) — this test
        # isolates gate re-resolution, not the rebuild itself.
        return None

    r._rebuild = _no_rebuild  # type: ignore[method-assign]

    asyncio.run(r.switch_agent("new-agent"))

    assert r.profile is new_profile
    assert r.plugin_gate == new_gate
    assert r.plugin_gate != old_gate


def test_hooks_fold_honors_the_gate(monkeypatch):
    """A gate-denied plugin's hooks are never folded into HooksConfig."""
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HookEvent, HooksConfig, HookSpec

    specs = [
        HookSpec(name="alpha:UserPromptSubmit:0", event=HookEvent.pre_turn,
                 shell="echo hi", plugin_id="cc/alpha"),
        HookSpec(name="beta:UserPromptSubmit:0", event=HookEvent.pre_turn,
                 shell="echo hi", plugin_id="cc/beta"),
    ]
    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", lambda **kw: specs)

    base = HooksConfig(hooks=[])
    out = _fold_plugin_hooks(base, PluginConfig(enabled=True, allow=("cc/alpha",)),
                             headless=False)
    assert [h.plugin_id for h in out.hooks] == ["cc/alpha"]


def test_hooks_fold_master_off_folds_nothing(monkeypatch):
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HookEvent, HooksConfig, HookSpec

    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", lambda **kw: [
        HookSpec(name="a:X:0", event=HookEvent.pre_turn, shell="x", plugin_id="cc/a")])
    out = _fold_plugin_hooks(HooksConfig(hooks=[]), PluginConfig(enabled=False),
                             headless=False)
    assert out.hooks == []


def test_hooks_fold_no_gate_is_todays_behavior(monkeypatch):
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HookEvent, HooksConfig, HookSpec

    specs = [HookSpec(name="a:X:0", event=HookEvent.pre_turn, shell="x", plugin_id="cc/a")]
    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", lambda **kw: specs)
    out = _fold_plugin_hooks(HooksConfig(hooks=[]), None, headless=False)
    assert [h.plugin_id for h in out.hooks] == ["cc/a"]


def test_hooks_fold_never_raises(monkeypatch):
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HooksConfig

    def _boom(**kw):
        raise RuntimeError("registry exploded")

    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", _boom)
    base = HooksConfig(hooks=[])
    assert _fold_plugin_hooks(base, None, headless=False) is base


def test_session_gate_reads_the_runner(monkeypatch):
    from app.commands.prompt_macros import _session_gate

    gate = PluginConfig(enabled=True, allow=("cc/x",))

    class _S:
        pass

    s = _S()
    s.runner = type("R", (), {"plugin_gate": gate})()
    assert _session_gate(s) == gate


def test_session_gate_prefers_a_direct_attribute():
    from app.commands.prompt_macros import _session_gate

    gate = PluginConfig(enabled=False)
    s = type("S", (), {"plugin_gate": gate})()
    assert _session_gate(s) == gate


def test_session_gate_is_none_when_absent():
    from app.commands.prompt_macros import _session_gate

    assert _session_gate(type("S", (), {})()) is None


def test_plugin_gate_denies():
    from app.commands.prompt_macros import plugin_gate_denies

    assert plugin_gate_denies("cc/x", PluginConfig(enabled=False)) is True
    assert plugin_gate_denies("cc/x", PluginConfig(enabled=True, allow=("cc/y",))) is True
    assert plugin_gate_denies("cc/x", PluginConfig(enabled=True, deny=("cc/x",))) is True
    assert plugin_gate_denies("cc/x", PluginConfig(enabled=True, allow=("cc/*",))) is False
    assert plugin_gate_denies("cc/x", None) is False


def test_macro_declines_when_gate_denies(monkeypatch, capsys):
    from rich.console import Console

    from app.commands.prompt_macros import make_prompt_command

    cmd = make_prompt_command("x:go", "do $ARGUMENTS", "d", "cc/x")

    class _S:
        thread_id = "t1"
        plugin_gate = PluginConfig(enabled=False)
        pending_human = None

    s = _S()
    console = Console(record=True, width=100)
    cmd.handler(s, "args", console)
    assert s.pending_human is None  # no turn queued
    assert "not active" in console.export_text()
