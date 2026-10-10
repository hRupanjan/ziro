"""Agent resolution accepts the meta.yaml NAME as well as the folder id.

Repro of: ``python -m ziro_cli.main --agent Generalist`` failing because only ids
resolved. ``get_agent_profile`` now matches id → name → case-insensitive, with the
exact id winning a tie.
"""

from __future__ import annotations

import pytest

from ziro.core import agent_profiles as ap
from ziro.core.agent_profiles import AgentProfile, get_agent_profile


def _fakes() -> list[AgentProfile]:
    return [
        AgentProfile(agent_id="default", name="Generalist", description="", config_dir=None),
        AgentProfile(
            agent_id="researcher", name="Researcher (host shell)",
            description="", config_dir=None,
        ),
    ]


def test_resolves_by_id(monkeypatch):
    monkeypatch.setattr(ap, "all_agent_profiles", _fakes)
    assert get_agent_profile("default").agent_id == "default"


def test_resolves_by_meta_name(monkeypatch):
    monkeypatch.setattr(ap, "all_agent_profiles", _fakes)
    assert get_agent_profile("Generalist").agent_id == "default"


def test_resolves_by_name_case_insensitively(monkeypatch):
    monkeypatch.setattr(ap, "all_agent_profiles", _fakes)
    assert get_agent_profile("generalist").agent_id == "default"
    assert get_agent_profile("researcher (host shell)").agent_id == "researcher"


def test_exact_id_wins_over_name_collision(monkeypatch):
    profiles = [
        AgentProfile(agent_id="alpha", name="beta", description="", config_dir=None),
        AgentProfile(agent_id="beta", name="other", description="", config_dir=None),
    ]
    monkeypatch.setattr(ap, "all_agent_profiles", lambda: profiles)
    assert get_agent_profile("beta").agent_id == "beta"  # id match beats name match


def test_unknown_lists_names_and_ids(monkeypatch):
    monkeypatch.setattr(ap, "all_agent_profiles", _fakes)
    with pytest.raises(ValueError, match=r"Generalist \(default\)"):
        get_agent_profile("nope")


def test_list_agent_profiles_filtered_by_flavour():
    from ziro.core.agent_profiles import list_agent_profiles
    ids = {p.agent_id for p in list_agent_profiles(flavour="research")}
    assert ids == {"researcher", "analyst", "writer"}
    ids_chat = {p.agent_id for p in list_agent_profiles(flavour="chat")}
    assert ids_chat == {"default"}
    assert len(list_agent_profiles(flavour=None)) >= 3  # unfiltered
