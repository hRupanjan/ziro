"""F22 — flavours: layered resolution, apply, init --flavour, /flavour dispatch."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.core import agent_profiles as ap
from app.core.flavours import FlavourManifest, load_flavour


# --- bundled manifests are valid -------------------------------------------


def test_bundled_flavours_resolve(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    names = set(ap.list_flavour_names())
    assert {"minimal", "research", "coder", "voice-assistant", "guarded"} <= names


def test_bundled_flavours_reference_real_ids(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    real_agents = {p.agent_id for p in ap.all_agent_profiles()}
    caps = {"voice-local", "guardrails-local", "shell", "webfetch", "fs_write"}
    for man in ap.all_flavours():
        assert man.default_agent in real_agents, man.name
        for c in man.capabilities:
            assert c in caps, (man.name, c)


# --- layered resolution -----------------------------------------------------


def test_project_flavour_shadows_bundled(monkeypatch, tmp_path) -> None:
    proj = tmp_path / "proj"
    fdir = proj / ".ziro" / "flavours"
    fdir.mkdir(parents=True)
    (fdir / "research.yaml").write_text(
        "name: research\ndescription: PROJECT research\ndefault_agent: default\n"
    )
    (fdir / "myflavour.yaml").write_text("name: myflavour\ndefault_agent: default\n")
    monkeypatch.setenv("ZIRO_PROJECT", str(proj))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    man = ap.get_flavour("research")
    assert man.description == "PROJECT research"  # project shadows bundled
    assert "myflavour" in ap.list_flavour_names()  # project-only added


def test_get_flavour_unknown_raises(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    with pytest.raises(ValueError):
        ap.get_flavour("does-not-exist")


def test_malformed_manifest_degrades(tmp_path) -> None:
    p = tmp_path / "broken.yaml"
    p.write_text(": : not yaml : :\n")
    man = load_flavour(p)
    assert man.name == "broken"      # stem fallback
    assert man.default_agent == "default"
    assert man.capabilities == ()


def test_manifest_carries_provider_and_effort(tmp_path) -> None:
    p = tmp_path / "x.yaml"
    p.write_text(
        "name: x\ndefault_agent: default\nmodel: m\nprovider: openrouter\n"
        "reasoning_effort: low\n"
    )
    man = load_flavour(p)
    assert (man.model, man.provider, man.reasoning_effort) == ("m", "openrouter", "low")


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

    async def rebuild_for_model(self, model):
        self.calls.append(("model", model))

    async def rebuild_for_effort(self, effort):
        self.calls.append(("effort", effort))


def test_apply_flavour_order_and_swap() -> None:
    from app.core.flavour_apply import apply_flavour

    man = FlavourManifest(
        name="research", description="", default_agent="researcher",
        capabilities=("webfetch", "shell"),
        policies={"researcher/guardrails_policy.yaml": {"enabled": False}},
        model="m", reasoning_effort="low",
    )
    session, manager = _StubSession(), _StubManager(ready=True)
    result = asyncio.run(apply_flavour(man, session, manager, mode="auto"))
    assert manager.overrides == [("researcher", "guardrails_policy.yaml", "enabled", False)]
    assert [a[0] for a in manager.added] == ["webfetch", "shell"]
    # agent swap first, then model + effort (C9)
    assert session.calls == [("agent", "researcher"), ("model", "m"), ("effort", "low")]
    assert result.pending == []


def test_apply_flavour_unavailable_capability_still_swaps() -> None:
    from app.core.flavour_apply import apply_flavour

    man = FlavourManifest(
        name="voice-assistant", description="", default_agent="default",
        capabilities=("voice-local",),
    )
    session, manager = _StubSession(), _StubManager(ready=False)  # guided / not ready
    result = asyncio.run(apply_flavour(man, session, manager))
    assert result.pending == ["voice-local"]
    assert ("agent", "default") in session.calls  # swap still happened (no hard-fail)


# --- init --flavour ---------------------------------------------------------


def test_init_flavour_seeds_and_overrides(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    from app.cli.init import init_project
    import yaml

    root = init_project(tmp_path, flavour="coder")
    # seeded from the coder flavour's default_agent (researcher)
    assert (root / "agents" / "researcher" / "meta.yaml").is_file()
    reg = yaml.safe_load((root / "agents" / "researcher" / "registry.yaml").read_text()) \
        if (root / "agents" / "researcher" / "registry.yaml").exists() \
        else yaml.safe_load((root / "agents" / "registry.yaml").read_text())
    assert reg["default"] == "researcher"
    # coder's shell override merged in
    shell = yaml.safe_load((root / "agents" / "researcher" / "shell_policy.yaml").read_text())
    assert shell["enabled"] is True
    assert shell["mode"] == "host"


# --- /flavour + /capability dispatch ---------------------------------------


def test_flavour_command_dispatch(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "nouser"))
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    from rich.console import Console

    from app.commands.builtins import register_builtins
    from app.commands.registry import CommandRegistry

    reg = CommandRegistry()
    register_builtins(reg)

    class _Sess:
        pending_coro = None
        active_flavour = None

        async def use_flavour(self, man):
            return None

    import io

    console = Console(file=io.StringIO())
    sess = _Sess()
    reg.dispatch("/flavour", sess, console)          # list — no queue
    assert sess.pending_coro is None
    reg.dispatch("/flavour use research", sess, console)
    assert sess.pending_coro is not None             # queued the apply
    # clean up the un-awaited coroutine
    sess.pending_coro.close()
