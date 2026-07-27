"""Shared foreground/background routing (spec 2026-07-27)."""

from __future__ import annotations

import pytest

from ziro.core.background import resolve_background
from ziro.subagents.models import SpawnPolicy
from ziro.tools.shell_models import ShellConfig


@pytest.mark.parametrize(
    "mode,param,expected",
    [
        ("auto", False, False),
        ("auto", True, True),
        ("always", False, True),
        ("always", True, True),
        ("never", False, False),
        ("never", True, False),
    ],
)
def test_resolve_background_matrix(mode, param, expected):
    assert resolve_background(mode, param) is expected


def test_shell_config_background_defaults():
    cfg = ShellConfig()
    assert cfg.background == "auto"
    assert cfg.timeout_s == 120.0
    assert cfg.max_background == 4


def test_spawn_policy_background_defaults():
    p = SpawnPolicy()
    assert p.background == "auto"
    assert p.timeout_s == 300.0
    assert p.max_background == 4
    assert not hasattr(p, "enable_background")


def test_spawn_policy_clamps_max_parallel_to_max_background():
    p = SpawnPolicy(max_parallel=9, max_background=4)
    assert p.max_parallel == 4


def test_spawn_policy_leaves_valid_max_parallel_alone():
    p = SpawnPolicy(max_parallel=3, max_background=4)
    assert p.max_parallel == 3
