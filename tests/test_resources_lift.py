"""Phase 2 of config consolidation: subagent fan-out and the job pool read from
the top-level ``resources:`` tier when set, falling back to the legacy per-agent
field otherwise. This dissolves the "which agent's policy wins" ambiguity — the
instance value is stable across a mid-thread agent switch.

Design: docs/superpowers/specs/2026-07-31-config-consolidation-design.md
"""
from __future__ import annotations

from pathlib import Path

import yaml

from ziro.core import resources as R
from ziro.queue.models import QueueConfig
from ziro.subagents.models import SpawnPolicy


def _settings(tmp_path: Path, resources: dict) -> Path:
    layer = tmp_path / "user"
    layer.mkdir(exist_ok=True)
    (layer / "settings.yaml").write_text(
        yaml.safe_dump({"resources": resources}), encoding="utf-8"
    )
    return layer


def test_subagent_caps_fall_back_to_policy(tmp_path, monkeypatch):
    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [tmp_path])
    pol = SpawnPolicy(max_parallel=2, max_background=5)
    assert R.subagent_caps(pol) == (2, 5)  # no resources section → policy wins


def test_subagent_caps_resources_override_policy(tmp_path, monkeypatch):
    layer = _settings(tmp_path, {"subagents": {"max_parallel": 7, "max_background": 9}})
    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [layer])
    pol = SpawnPolicy(max_parallel=2, max_background=5)
    assert R.subagent_caps(pol) == (7, 9)  # instance value wins


def test_subagent_caps_partial_override(tmp_path, monkeypatch):
    """Only max_parallel set at instance level; max_background still per-agent."""
    layer = _settings(tmp_path, {"subagents": {"max_parallel": 3}})
    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [layer])
    pol = SpawnPolicy(max_parallel=1, max_background=8)
    assert R.subagent_caps(pol) == (3, 8)


def test_subagent_caps_clamps(tmp_path, monkeypatch):
    layer = _settings(tmp_path, {"subagents": {"max_parallel": 20, "max_background": 4}})
    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [layer])
    assert R.subagent_caps(SpawnPolicy())[0] == 4  # clamped to background


def test_job_setting_fallback_and_override(tmp_path, monkeypatch):
    layer = _settings(tmp_path, {"jobs": {"workers": 6}})
    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [layer])
    cfg = QueueConfig(workers=2, max_depth=32)
    assert R.job_setting(cfg, "workers") == 6  # resources wins
    assert R.job_setting(cfg, "max_depth") == 32  # falls back to per-agent


def test_scratch_and_bg_shell_settings(tmp_path, monkeypatch):
    from ziro.fs.models import FsConfig
    from ziro.tools.shell_models import ShellConfig

    layer = _settings(
        tmp_path,
        {"scratch": {"ttl_days": 30}, "background_shells": {"ttl_hours": 72}},
    )
    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [layer])
    assert R.scratch_setting(FsConfig(), "ttl_days") == 30  # resources wins
    assert R.scratch_setting(FsConfig(), "clear_on_resume") is False  # fallback
    assert R.bg_shell_ttl_hours(ShellConfig()) == 72  # resources wins


# --- fs security floor (extend-only) ----------------------------------------


def test_fs_floor_survives_agent_shrinking_deny_paths(tmp_path, monkeypatch):
    """An agent that sets deny_paths: [] cannot drop below the shipped floor."""
    from ziro.fs.models import FsConfig

    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [tmp_path])
    eff = R.effective_fs_deny_paths(FsConfig(deny_paths=[]))
    assert ".env" in eff and ".ziro" in eff and "permissions.yaml" in eff


def test_fs_floor_unions_agent_extensions(tmp_path, monkeypatch):
    from ziro.fs.models import FsConfig

    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [tmp_path])
    eff = R.effective_fs_deny_paths(FsConfig(deny_paths=["secret_dir"]))
    assert "secret_dir" in eff and ".env" in eff  # extension + floor


def test_fs_floor_extended_by_security_section(tmp_path, monkeypatch):
    layer = tmp_path / "user"
    layer.mkdir()
    (layer / "settings.yaml").write_text(
        yaml.safe_dump({"security": {"fs_deny_paths": ["*.secret"]}}), encoding="utf-8"
    )
    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [layer])
    assert "*.secret" in R.fs_deny_floor() and ".env" in R.fs_deny_floor()
