"""F21 — capability registry + manager (pure path/import/subprocess math)."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import cast

import pytest

from ziro.capabilities import manager as mgr
from ziro.capabilities.builtins import SHELL, VOICE_LOCAL, WEBFETCH
from ziro.capabilities.context import CapabilityContext
from ziro.capabilities.models import ModelArtifact, PolicyPatch, Step
from ziro.capabilities.registry import CapabilityRegistry, build_capability_registry
from ziro.core.agent_profiles import AgentProfile
from ziro.tools.registry import ToolRegistry


class _FakeProfile:
    """Reads real policy configs from a per-agent dir (so flips are observed)."""

    def __init__(self, agent_dir: Path, agent_id: str = "t") -> None:
        self.agent_id = agent_id
        self.config_dir = agent_dir

    def _resolve(self, filename: str) -> Path:
        return self.config_dir / filename

    def load_shell_config(self):
        from ziro.core.config import load_shell_config

        return load_shell_config(self.config_dir / "shell_policy.yaml")

    def load_webfetch_config(self):
        from ziro.core.config import load_webfetch_config

        return load_webfetch_config(self.config_dir / "webfetch_policy.yaml")

    def load_fs_config(self):
        from ziro.core.config import load_fs_config

        return load_fs_config(self.config_dir / "fs_policy.yaml")


def test_read_policy_value_reads_settings_section_and_reflects_flip(tmp_path, monkeypatch):
    """A real AgentProfile (settings.yaml) reports the shipped value via _section,
    and a writable-layer flip is reflected — the config-consolidation read path
    that FakeProfile-based tests do not exercise."""
    import yaml

    from ziro.core.agent_profiles import AgentProfile

    bundled = tmp_path / "bundled"
    project = tmp_path / "proj"
    (bundled / "agents" / "t").mkdir(parents=True)
    (project / "agents" / "t").mkdir(parents=True)
    # bundled ships shell enabled via settings.yaml (the converted-agent shape)
    (bundled / "agents" / "t" / "settings.yaml").write_text(
        yaml.safe_dump({"shell": {"enabled": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(
        "ziro.core.agent_profiles.resolve_config_layers", lambda: [project, bundled]
    )
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: None)
    profile = AgentProfile(agent_id="t", name="t", description="", config_dir=project / "agents" / "t")
    ctx = CapabilityContext(
        profile=profile, registry=ToolRegistry(), store=None,
        models_dir=tmp_path / "models", layer_root=project,
    )
    patch = PolicyPatch("shell_policy.yaml", "enabled")
    assert mgr.read_policy_value(ctx, patch) is True  # shipped settings.yaml value

    mgr.CapabilityManager(build_capability_registry(), ctx)._apply_policy(patch, on=False)
    # No cache-clear: the flip writes a split file, which _section reads fresh
    # (only settings.yaml parses are memoized), so a flip is observed immediately.
    assert mgr.read_policy_value(ctx, patch) is False  # writable-layer flip wins


@pytest.fixture
def ctx(tmp_path: Path) -> CapabilityContext:
    layer = tmp_path / ".ziro"
    agent_dir = layer / "agents" / "t"
    agent_dir.mkdir(parents=True)
    return CapabilityContext(
        profile=cast(AgentProfile, _FakeProfile(agent_dir)),
        registry=ToolRegistry(),
        store=None,
        models_dir=tmp_path / "models",
        layer_root=layer,
    )


# --- registry --------------------------------------------------------------


def test_registry_builds_five_builtins() -> None:
    reg = build_capability_registry()
    ids = {c.id for c in reg.all()}
    assert ids == {"guardrails-local", "voice-local", "shell", "webfetch", "fs_write"}


def test_registry_get_unknown_raises() -> None:
    reg = CapabilityRegistry()
    with pytest.raises(ValueError):
        reg.get("nope")


# --- detect ----------------------------------------------------------------


def test_detect_no_extras_deps_always_present(ctx) -> None:
    # shell has empty probe_imports → deps_present True regardless of env.
    st = SHELL.detect(ctx)
    assert st.deps_present is True
    assert st.enabled is False  # policy not flipped yet


def test_detect_reads_flipped_policy(ctx) -> None:
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    m.add("shell")  # flips shell_policy.yaml enabled:true + re-registers
    assert SHELL.detect(ctx).enabled is True


def test_detect_models_present_and_sha(ctx, monkeypatch) -> None:
    # voice-local artifact present iff the dest file exists (sha None → any).
    art_path = ctx.models_dir / "voices" / "en_US-amy-medium.onnx"
    monkeypatch.setattr(mgr.importlib.util, "find_spec", lambda n: object())
    assert VOICE_LOCAL.detect(ctx).models_present is False
    art_path.parent.mkdir(parents=True)
    art_path.write_bytes(b"x")
    assert VOICE_LOCAL.detect(ctx).models_present is True


# --- policy round-trip -----------------------------------------------------


def test_policy_flip_round_trip(ctx) -> None:
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    patch = PolicyPatch("webfetch_policy.yaml", "enabled")
    m._apply_policy(patch, on=True)
    assert mgr.read_policy_value(ctx, patch) is True
    m._apply_policy(patch, on=False)
    assert mgr.read_policy_value(ctx, patch) is False


def test_policy_read_write_same_path(ctx) -> None:
    # C8: detect() read and add() write must resolve the SAME file.
    patch = PolicyPatch("shell_policy.yaml", "enabled")
    assert mgr._policy_path(ctx, patch) == ctx.layer_root / "agents" / "t" / "shell_policy.yaml"
    p2 = PolicyPatch("x.yaml", "k", scope="project-default")
    assert mgr._policy_path(ctx, p2) == ctx.layer_root / "x.yaml"


def test_policy_preserves_other_keys(ctx) -> None:
    f = ctx.layer_root / "agents" / "t" / "shell_policy.yaml"
    f.write_text("mode: host\nenabled: false\n")
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    m._apply_policy(PolicyPatch("shell_policy.yaml", "enabled"), on=True)
    import yaml

    data = yaml.safe_load(f.read_text())
    assert data["enabled"] is True
    assert data["mode"] == "host"  # untouched


# --- refactor parity (shell / webfetch re-register through the shared seam) --


def test_add_shell_registers_tool_like_bootstrap(ctx) -> None:
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    m.add("shell")
    assert "shell" in ctx.registry.namespaces()
    # Parity: a fresh build_local_registry-style registration yields the same tool set.
    from ziro.tools.bootstrap import register_optional_tool

    fresh = ToolRegistry()
    register_optional_tool(fresh, ctx.profile, "shell")
    assert fresh.namespaces() == {"shell"}


def test_remove_shell_unregisters(ctx) -> None:
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    m.add("shell")
    assert "shell" in ctx.registry.namespaces()
    m.remove("shell")
    assert "shell" not in ctx.registry.namespaces()


def test_add_webfetch_registers(ctx) -> None:
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    m.add("webfetch")
    assert "webfetch" in ctx.registry.namespaces()


# --- manager add (auto vs guided) via injected env + fakes -----------------


def _force_env(monkeypatch, *, can_pip: bool) -> None:
    monkeypatch.setattr(mgr, "_detect_installer", lambda: "pip")
    monkeypatch.setattr(mgr, "_site_packages_writable", lambda: can_pip)
    monkeypatch.setattr(mgr, "_network_reachable", lambda *a, **k: can_pip)
    monkeypatch.setattr(mgr.sys, "prefix", "/venv")
    monkeypatch.setattr(mgr.sys, "base_prefix", "/base")


def test_add_auto_step_order_only_declared_extras(ctx, monkeypatch) -> None:
    _force_env(monkeypatch, can_pip=True)
    # deps absent until the (fake) install runs, then present.
    state = {"installed": False}
    monkeypatch.setattr(
        mgr.importlib.util, "find_spec",
        lambda n: object() if state["installed"] else None,
    )
    installed: list = []

    def _fake_install(self, extras, env):
        installed.append(extras)
        state["installed"] = True
        return Step("pip", "x")

    monkeypatch.setattr(mgr.CapabilityManager, "_install", _fake_install)
    monkeypatch.setattr(
        mgr.CapabilityManager, "_download_artifact",
        lambda self, art: Step("model", art.dest),
    )
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    result = m.add("voice-local")
    kinds = [s.kind for s in result.steps]
    assert kinds == ["pip", "model", "policy", "hotload"]
    assert installed == [("voice-local",)]  # only the declared extra
    assert result.state.enabled is True


def test_add_guided_no_pip_returns_command(ctx, monkeypatch) -> None:
    _force_env(monkeypatch, can_pip=False)
    monkeypatch.setattr(mgr.importlib.util, "find_spec", lambda n: None)  # deps absent
    monkeypatch.setattr(
        mgr.CapabilityManager, "_download_artifact",
        lambda self, art: Step("model", art.dest),
    )
    called = []
    monkeypatch.setattr(
        mgr.CapabilityManager, "_install",
        lambda self, extras, env: called.append(extras),
    )
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    result = m.add("voice-local")
    assert called == []  # no install attempted
    guided = [s for s in result.steps if s.kind == "guided"]
    assert guided and "ziro[voice-local]" in guided[0].detail
    assert result.deps_pending is True
    # policy still flipped even in guided mode
    assert result.state.enabled is True


# --- env detection + installer probe ---------------------------------------


def test_can_pip_truth_table() -> None:
    from ziro.capabilities.models import InstallEnv

    assert InstallEnv(False, True, True, True, "pip").can_pip is True
    assert InstallEnv(True, True, True, True, "pip").can_pip is False   # frozen
    assert InstallEnv(False, False, True, True, "pip").can_pip is False  # not venv
    assert InstallEnv(False, True, False, True, "pip").can_pip is False  # not writable
    assert InstallEnv(False, True, True, False, "pip").can_pip is False  # offline
    assert InstallEnv(False, True, True, True, None).can_pip is False    # no installer


def test_pyapp_private_python_counts_as_an_own_environment(monkeypatch) -> None:
    # PyApp's unpacked Python has sys.prefix == sys.base_prefix, but it belongs to ziro.
    monkeypatch.setattr(mgr.sys, "prefix", mgr.sys.base_prefix)
    monkeypatch.delenv("PIPX_HOME", raising=False)
    monkeypatch.delenv("PYAPP", raising=False)
    monkeypatch.setattr(mgr, "_network_reachable", lambda: True)
    m = mgr.CapabilityManager.__new__(mgr.CapabilityManager)
    assert m._detect_env().in_venv is ("pipx" in mgr.sys.prefix.lower())
    monkeypatch.setenv("PYAPP", "1")
    assert m._detect_env().in_venv is True


def test_installer_probe_prefers_pip_then_uv(monkeypatch) -> None:
    monkeypatch.setattr(mgr.importlib.util, "find_spec", lambda n: object())
    assert mgr._detect_installer() == "pip"
    monkeypatch.setattr(mgr.importlib.util, "find_spec", lambda n: None)
    monkeypatch.setattr(mgr.shutil, "which", lambda x: "/usr/bin/uv" if x == "uv" else None)
    assert mgr._detect_installer() == "uv"
    monkeypatch.setattr(mgr.shutil, "which", lambda x: "/usr/bin/pipx" if x == "pipx" else None)
    assert mgr._detect_installer() == "pipx"
    monkeypatch.setattr(mgr.shutil, "which", lambda x: None)
    assert mgr._detect_installer() is None


def test_install_argv_shapes() -> None:
    m = mgr.CapabilityManager(build_capability_registry(), _stub_ctx())
    assert m._install_argv(("voice-local",), "pip") == [
        sys.executable, "-m", "pip", "install", "ziro[voice-local]"
    ]
    assert m._install_argv(("voice-local",), "uv") == [
        "uv", "pip", "install", "--python", sys.executable, "ziro[voice-local]"
    ]


def _stub_ctx() -> CapabilityContext:
    class _P:
        agent_id = "t"

        def _resolve(self, f):
            return Path(f)

    return CapabilityContext(
        profile=cast(AgentProfile, _P()), registry=ToolRegistry(), store=None,
        models_dir=Path("."), layer_root=Path("."),
    )


# --- describe_missing (B4 — /voice guided setup reads this) ----------------


def test_describe_missing_lists_policy_deps_and_model(ctx, monkeypatch) -> None:
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    monkeypatch.setattr(mgr.importlib.util, "find_spec", lambda n: None)  # nothing installed
    missing = m.describe_missing("voice-local")
    assert "voice_policy.yaml disabled" in missing
    assert any("faster_whisper" in x for x in missing)
    assert any("piper" in x for x in missing)
    assert any("en_US-amy-medium.onnx" in x for x in missing)


def test_describe_missing_empty_when_everything_present(ctx, monkeypatch) -> None:
    monkeypatch.setattr(mgr.importlib.util, "find_spec", lambda n: object())
    art_path = ctx.models_dir / "voices" / "en_US-amy-medium.onnx"
    art_path.parent.mkdir(parents=True)
    art_path.write_bytes(b"x")
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    m._apply_policy(PolicyPatch("voice_policy.yaml", "enabled"), on=True)
    assert m.describe_missing("voice-local") == []


def test_describe_missing_no_extras_ignores_deps(ctx) -> None:
    # shell has no probe_imports/model_artifacts — only the policy flag can be
    # "missing" for it.
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    assert m.describe_missing("shell") == ["shell_policy.yaml disabled"]
    m.add("shell")
    assert m.describe_missing("shell") == []


def test_status_reads_all(ctx) -> None:
    m = mgr.CapabilityManager(build_capability_registry(), ctx)
    st = m.status()
    assert set(st) == {"guardrails-local", "voice-local", "shell", "webfetch", "fs_write"}
    assert st["shell"].deps_present is True
