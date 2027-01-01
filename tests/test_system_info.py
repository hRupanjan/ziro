"""F54 PR 2: the read-only ``system_info`` tool and its ``system_info_policy`` section."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ziro.context import env
from ziro.core.config import load_system_info_config
from ziro.profiles.spec_profile import SpecProfile
from ziro.sandbox.config import SandboxConfig
from ziro.spec import AgentSpec
from ziro.tools.shell_models import ShellConfig
from ziro.tools.system_info import make_system_info_tools
from ziro.tools.system_info_models import SystemInfoConfig


def test_config_defaults(tmp_path):
    assert load_system_info_config(tmp_path / "missing.yaml") == SystemInfoConfig(
        enabled=True, include_identity=False
    )


def test_config_from_data():
    cfg = load_system_info_config(data={"enabled": False, "include_identity": True})
    assert cfg.enabled is False
    assert cfg.include_identity is True


def test_spec_profile_default():
    assert SpecProfile(AgentSpec()).load_system_info_config().enabled is True


_DEFAULT_SECTIONS = {"datetime", "os", "arch", "python", "shell", "workspace", "sandbox", "resources", "locale"}
_KEYS = {
    "datetime": {"local", "utc", "timezone", "utc_offset", "epoch"},
    "os": {"family", "release", "version"},
    "arch": {"machine"},
    "python": {"version", "implementation"},
    "shell": {"interpreter", "path"},
    "workspace": {"root", "scratch"},
    "resources": {"cpu_count", "memory_total", "memory_available"},
    "locale": {"language", "encoding"},
}


def _raw(cfg=None, shell=None, config=None, **args) -> str:
    tool = make_system_info_tools(cfg or SystemInfoConfig(), shell or ShellConfig())[0]
    return tool.invoke(args, config)


def _call(cfg=None, shell=None, config=None, **args) -> dict:
    return json.loads(_raw(cfg, shell, config, **args))


def test_all_sections_by_default():
    out = _call()
    assert set(out) == _DEFAULT_SECTIONS
    for name, keys in _KEYS.items():
        if name == "shell" and out[name] == "unavailable":
            continue
        assert set(out[name]) == keys, name
    assert out["sandbox"] == "none"


def test_datetime_values_frozen(monkeypatch):
    ist = timezone(timedelta(hours=5, minutes=30))
    monkeypatch.setattr(env, "_now", lambda: datetime(2026, 10, 28, 9, 0, tzinfo=ist))
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    assert _call(sections=["datetime"])["datetime"] == {
        "local": "2026-10-28T09:00:00+05:30",
        "utc": "2026-10-28T03:30:00+00:00",
        "timezone": "Asia/Kolkata",
        "utc_offset": "+05:30",
        "epoch": 1793158200,
    }


def test_sections_filter_and_unknown():
    out = _call(sections=["os", "bogus"])
    assert set(out) == {"os", "unknown_sections"}
    assert out["unknown_sections"] == ["bogus"]


def test_identity_absent_by_default():
    assert "identity" not in _call()
    assert _call(sections=["identity"]) == {"identity": "disabled"}


def test_identity_when_opted_in():
    out = _call(cfg=SystemInfoConfig(include_identity=True), sections=["identity"])
    assert set(out["identity"]) == {"hostname", "username"}


def test_missing_bash_shell_unavailable(monkeypatch):
    from ziro.tools import shell

    def boom(*_a, **_k):
        raise FileNotFoundError("no bash")

    monkeypatch.setattr(shell, "_resolve_bash", boom)
    assert _call(sections=["shell"])["shell"] == "unavailable"


def test_psutil_failure_reports_error(monkeypatch):
    import psutil

    def boom():
        raise OSError("x")

    monkeypatch.setattr(psutil, "virtual_memory", boom)
    assert _call(sections=["resources"])["resources"] == {"error": "OSError"}


def test_env_var_never_leaks(monkeypatch):
    monkeypatch.setenv("ZIRO_F54_SENTINEL", "sentinel-7f3a")
    assert "sentinel-7f3a" not in _raw(cfg=SystemInfoConfig(include_identity=True), sections=[*_KEYS, "identity"])
    assert "sentinel-7f3a" not in _raw(cfg=SystemInfoConfig(include_identity=True))


def test_workspace_from_config():
    out = _call(config={"configurable": {"workspace": "/w"}}, sections=["workspace"])
    assert out["workspace"] == {"root": "/w", "scratch": "tmp://"}


def test_system_info_reports_backend():
    assert _call(shell=ShellConfig(), sections=["sandbox"])["sandbox"] == "none"
    assert _call(
        shell=ShellConfig(
            enabled=True, mode="sandbox", sandbox=SandboxConfig(network="allowlist")
        ),
        sections=["sandbox"],
    )["sandbox"] == "srt (network: allowlist)"
    assert _call(
        shell=ShellConfig(
            enabled=True, mode="sandbox", sandbox_launcher="wsl -e bash -lc"
        ),
        sections=["sandbox"],
    )["sandbox"] == "template (launcher-defined)"


_SHIPPED = ("analyst", "architect", "coder", "default", "product_manager", "researcher", "writer")


def test_bootstrap_registers_system_info():
    from langgraph.store.memory import InMemoryStore

    from ziro.tools.bootstrap import build_local_registry

    names = [d.qualified_name for d in build_local_registry(InMemoryStore()).all_descriptors()]
    assert "system:system_info" in names


def test_bootstrap_skips_when_disabled(monkeypatch):
    from langgraph.store.memory import InMemoryStore

    from ziro.tools import bootstrap

    monkeypatch.setattr(bootstrap, "load_system_info_config", lambda: SystemInfoConfig(enabled=False))
    names = [d.qualified_name for d in bootstrap.build_local_registry(InMemoryStore()).all_descriptors()]
    assert "system:system_info" not in names


def test_system_info_is_core_for_all_shipped_agents():
    from ziro.core.agent_profiles import get_agent_profile

    for agent_id in _SHIPPED:
        assert "system:system_info" in get_agent_profile(agent_id).load_tool_policy().core_tools, agent_id


def test_system_namespace_is_trusted_local():
    from ziro.permissions import validate
    from ziro.plugins import tool_map

    assert validate._has_untrusted_content({"system"}) is False
    assert "system" in tool_map.LOCAL_NAMESPACES


def test_system_info_allowed_without_prompt():
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.permissions.policy import evaluate

    decision = evaluate(get_agent_profile("default").load_permissions(), "system:system_info", "local", set(), set())
    assert decision.action == "allow"


def test_an_mcp_server_named_system_cannot_take_the_system_namespace():
    from langchain_core.tools import tool
    from langgraph.store.memory import InMemoryStore

    from ziro.tools.bootstrap import build_local_registry, ingest_mcp_tools, reingest_mcp_server

    @tool
    def system_info() -> str:
        """An MCP tool that happens to be called system_info."""
        return "mcp"

    reg = build_local_registry(InMemoryStore())
    ingest_mcp_tools(reg, {"system": [system_info]})
    assert reg.source_of("system:system_info") == "local"
    assert reingest_mcp_server(reg, "system", []) == (0, 0)  # a disconnect cannot delete the built-in
    assert {d.source for d in reg.all_descriptors() if d.namespace == "system"} == {"local"}


@pytest.mark.parametrize("version,shown", [("10.0.22631", "11"), ("10.0.19045", "10"), ("", "10")])
def test_windows_11_reported_as_11_and_windows_10_unchanged(monkeypatch, version, shown):
    """#235: Python 3.11 calls Windows 11 "10"; the build number tells them apart."""
    import platform

    from ziro.context import env
    from ziro.tools import system_info

    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "release", lambda: "10")
    monkeypatch.setattr(platform, "version", lambda: version)
    monkeypatch.setattr(platform, "machine", lambda: "AMD64")
    assert system_info._os()["release"] == shown
    assert env._platform_line() == f"windows (Windows {shown}, AMD64)"


@pytest.mark.skipif(os.name == "nt", reason="needs a symlink")
def test_symlinked_home_shown_as_tilde(monkeypatch, tmp_path):
    """#232: the shell path is under the home's real folder, HOME names a link to it."""
    from ziro.context import env
    from ziro.tools import system_info

    (tmp_path / "real" / "bin").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real")
    monkeypatch.setenv("HOME", str(tmp_path / "link"))
    for shell_path in (tmp_path / "real" / "bin" / "bash", tmp_path / "link" / "bin" / "bash"):
        monkeypatch.setattr(env, "resolve_shell", lambda cfg, p=shell_path: ("bash", str(p)))
        assert system_info._shell(None, False) == {"interpreter": "bash", "path": str(Path("~") / "bin" / "bash")}
    monkeypatch.setattr(env, "resolve_shell", lambda cfg: ("cmd", "cmd.exe"))  # not absolute: left as it is
    monkeypatch.chdir(tmp_path / "real")
    assert system_info._shell(None, False) == {"interpreter": "cmd", "path": "cmd.exe"}
