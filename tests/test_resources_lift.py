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
