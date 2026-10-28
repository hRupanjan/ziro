"""F54 PR 2: the read-only ``system_info`` tool and its ``system_info_policy`` section."""
from __future__ import annotations

from ziro.core.config import load_system_info_config
from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec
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
