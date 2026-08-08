"""Phase 3 of config consolidation: fold the legacy split per-agent files into a
single settings.yaml, and a write_section helper for config mutation.

Design: docs/superpowers/specs/2026-07-31-config-consolidation-design.md
"""
from __future__ import annotations

from pathlib import Path

import yaml

from ziro.core.agent_profiles import AgentProfile
from ziro.core.settings_io import (
    SECTION_MAP,
    fold_agent_dir,
    read_settings,
    write_section,
)


def _wr(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_write_section_creates_and_updates(tmp_path):
    write_section(tmp_path, "shell", {"enabled": True})
    assert read_settings(tmp_path)["shell"] == {"enabled": True}
    write_section(tmp_path, "tools", {"search_k": 9})
    doc = read_settings(tmp_path)
    assert doc["shell"] == {"enabled": True}  # untouched
    assert doc["tools"] == {"search_k": 9}  # added


def test_section_map_covers_the_known_files():
    assert SECTION_MAP["shell_policy.yaml"] == "shell"
    assert SECTION_MAP["meta.yaml"] == "meta"
    assert SECTION_MAP["plugin_config.yaml"] == "plugins"


def test_fold_agent_dir_folds_and_backs_up(tmp_path):
    agent = tmp_path / "agents" / "x"
    _wr(agent / "shell_policy.yaml", {"enabled": True})
    _wr(agent / "meta.yaml", {"name": "X", "model": "m1"})
    folded = fold_agent_dir(agent)
    assert set(folded) == {"shell", "meta"}
    doc = read_settings(agent)
    assert doc["shell"] == {"enabled": True}
    assert doc["meta"] == {"name": "X", "model": "m1"}
    # originals backed up, not left as live split files
    assert not (agent / "shell_policy.yaml").exists()
    assert (agent / "shell_policy.yaml.migrated").exists()


def test_fold_dry_run_writes_nothing(tmp_path):
    agent = tmp_path / "agents" / "x"
    _wr(agent / "shell_policy.yaml", {"enabled": True})
    folded = fold_agent_dir(agent, dry_run=True)
    assert folded == ["shell"]
    assert not (agent / "settings.yaml").exists()
    assert (agent / "shell_policy.yaml").exists()  # untouched


def test_folded_agent_resolves_identically(tmp_path, monkeypatch):
    """The end-to-end guarantee: an agent loads the same after folding."""
    bundled = tmp_path / "bundled"
    agent = bundled / "agents" / "x"
    _wr(agent / "shell_policy.yaml", {"enabled": True, "interpreter": "bash"})
    _wr(agent / "compaction_policy.yaml", {"trigger_pct": 0.6})
    monkeypatch.setattr(
        "ziro.core.agent_profiles.resolve_config_layers", lambda: [bundled]
    )
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: None)
    prof = AgentProfile(agent_id="x", name="X", description="", config_dir=None)
    before_shell = prof.load_shell_config()
    before_comp = prof.load_compaction_config()

    fold_agent_dir(agent)

    after = AgentProfile(agent_id="x", name="X", description="", config_dir=None)
    assert after.load_shell_config() == before_shell
    assert after.load_compaction_config() == before_comp
