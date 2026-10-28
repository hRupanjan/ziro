"""F54 PR 2: the read-only ``system_info`` tool and its ``system_info_policy`` section."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from ziro.context import env
from ziro.core.config import load_system_info_config
from ziro.profiles.spec_profile import SpecProfile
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
    assert _call(sections=["resources"])["resources"] == {"error": "OSError: x"}


def test_env_var_never_leaks(monkeypatch):
    monkeypatch.setenv("ZIRO_F54_SENTINEL", "sentinel-7f3a")
    assert "sentinel-7f3a" not in _raw(cfg=SystemInfoConfig(include_identity=True), sections=[*_KEYS, "identity"])
    assert "sentinel-7f3a" not in _raw(cfg=SystemInfoConfig(include_identity=True))


def test_workspace_from_config():
    out = _call(config={"configurable": {"workspace": "/w"}}, sections=["workspace"])
    assert out["workspace"] == {"root": "/w", "scratch": "tmp://"}
